"""Non-gating audio measurements on mono 48 kHz PCM, shared by A/V and Voice."""

import math
import os
from functools import cache
from pathlib import Path

import numpy as np

RATE = 48_000
DNSMOS_MODEL = (
    "https://raw.githubusercontent.com/microsoft/DNS-Challenge/82f1b17e7776a43eee395d0f45bae8abb700ad00/DNSMOS/DNSMOS/sig_bak_ovr.onnx",
    "269fbebdb513aa23cddfbb593542ecc540284a91849ac50516870e1ac78f6edd",
)
AECMOS_MODEL = (
    "https://raw.githubusercontent.com/microsoft/AEC-Challenge/7e07e700817c45c729566ebcb255a68faaf33e58/AECMOS/AECMOS_local/Run_1668423760_Stage_0.onnx",
    "b57bc007046d7230008ad2b802cb378f998ff3d96be074389a4d07533b7d4aaf",
)
DNSMOS = ("dnsmos_sig", "dnsmos_bak", "dnsmos_ovr")
METRICS = ("clicks", "buzz_ms", "true_peak_dbtp", "clipped_samples", "loudness_lufs", *DNSMOS)


def _model(model, root):
    from .stamp import fetch

    from .stamp import default_cache

    return fetch((root or default_cache()) / "perceptual", model)


def prefetch(cache=None, *, aec=False):
    """Verify weights before starting the parallel graders."""
    _model(DNSMOS_MODEL, cache)
    if aec:
        _model(AECMOS_MODEL, cache)


@cache
def _session(model, root):
    os.environ["OMP_NUM_THREADS"] = os.environ["MKL_NUM_THREADS"] = "1"
    import onnxruntime as ort

    options = ort.SessionOptions()
    options.intra_op_num_threads = options.inter_op_num_threads = 1
    options.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
    return ort.InferenceSession(_model(model, root), options, providers=["CPUExecutionProvider"])


def artifacts(samples):
    """Port of moq test/audio-quality/clients/js/src/clicks.ts (a2edfea5), with its defaults."""
    residual = np.diff(samples.astype(float) / 32768, n=2, prepend=[0, 0])
    # Compare the spike to both 2 ms flanks, excluding three samples each side.
    width, guard = 96, 3
    span = width + guard
    energy = np.cumsum(np.r_[0, residual**2])
    windows = energy[width:] - energy[:-width]
    offset = width + 2 * guard + 1
    louder = np.maximum(windows[:-offset], windows[offset:])
    spike = np.abs(residual[span:-span])
    hits = np.flatnonzero((spike >= 0.001) & (spike**2 * width >= 16**2 * louder))
    clicks = 1 + int(np.count_nonzero(np.diff(hits) > RATE // 1000)) if len(hits) else 0

    # Fold complete groups of 64 render quanta. Give each non-quiet period
    # equal weight and reject repeating waveforms by correlation at lag two.
    period, fold = 128, 64
    periods = residual[:len(residual) // (period * fold) * period * fold].reshape(-1, period)
    power = periods**2
    total = power.sum(axis=1)
    loud = total >= period * 1e-5**2
    count = loud.reshape(-1, fold).sum(axis=1)
    bins = np.divide(power, total[:, None], where=loud[:, None], out=np.zeros_like(power))
    envelope = bins.reshape(-1, fold, period).sum(axis=1)
    low = sum(np.roll(envelope, i, axis=1) for i in range(-2, 3)).min(axis=1) / 5
    dot = np.einsum("ij,ij->i", periods[2:], periods[:-2])
    norm = np.sqrt(total[2:] * total[:-2])
    match = np.zeros_like(total)
    np.divide(dot, norm, where=loud[2:] & (norm > 0), out=match[2:])
    repeats = match.reshape(-1, fold).sum(axis=1)
    buzz = (count >= fold / 2) & (low * period <= (1 - 0.7) * count) & (repeats < 0.5 * count)
    return clicks, float(np.count_nonzero(buzz) * period * fold * 1000 / RATE)


def true_peak(samples):
    """BS.1770 Annex 2, 4x polyphase interpolation including the original samples."""
    signal = samples.astype(float) / 32768
    peak = np.max(np.abs(signal), initial=0)
    if not peak:
        return None
    # A Blackman-windowed sinc extending 1 ms in either direction.
    half = RATE // 1000
    time = np.arange(-4 * half, 4 * half + 1) / 4
    taps = np.sinc(time) * np.blackman(len(time))
    for phase in (1, 2, 3):
        kernel = taps[phase::4]
        peak = max(peak, np.abs(np.convolve(signal, kernel / kernel.sum())).max())
    return float(20 * np.log10(peak))


def loudness(samples):
    """BS.1770-4 Annex 1, mono K-weighting and integrated loudness."""
    hop = RATE // 10
    if len(samples) < 4 * hop:
        return None
    # Evaluate the two causal biquads (Tables 1 and 2) in the frequency
    # domain. Pad a block so the slowest pole (0.995) decays below roundoff
    # before the response can wrap back to the start.
    size = 1 << (len(samples) + 4 * hop - 1).bit_length()
    spectrum = np.fft.rfft(samples.astype(float) / 32768, size)
    for b, a in (
        ([1.53512485958697, -2.69169618940638, 1.19839281085285], [1, -1.69065929318241, 0.73248077421585]),
        ([1, -2, 1], [1, -1.99004745483398, 0.99007225036621]),
    ):
        spectrum *= np.fft.rfft(b, size) / np.fft.rfft(a, size)
    weighted = np.fft.irfft(spectrum, size)[:len(samples) // hop * hop]
    power = (weighted.reshape(-1, hop)**2).mean(axis=1)
    blocks = np.lib.stride_tricks.sliding_window_view(power, 4).mean(axis=1)
    absolute = blocks[blocks > 10 ** ((-70 + 0.691) / 10)]
    if not len(absolute):
        return None
    gated = absolute[absolute > absolute.mean() / 10]
    return float(-0.691 + 10 * np.log10(gated.mean()))


def resample_16k(samples):
    """The Voice ASR windowed-sinc low-pass filter, followed by 3:1 decimation."""
    kernel = np.sinc(np.arange(-12, 13) / 3) * np.hamming(25)
    filtered = np.convolve(np.pad(samples.astype(float), 12), kernel / kernel.sum(), mode="valid")
    return filtered[:3 * round(len(samples) / 3):3].astype(np.float32) / 32768


def score_dnsmos(samples_48k, cache=None):
    """Microsoft DNSMOS P.835, calibrated per window before averaging."""
    # Use the graders' existing 10 ms activity floor of 32 PCM units.
    step = RATE // 100
    frames = samples_48k[:len(samples_48k) // step * step].reshape(-1, step)
    if np.count_nonzero((frames.astype(float)**2).mean(axis=1) >= 32**2) < 50:
        return dict.fromkeys(DNSMOS)
    signal = resample_16k(samples_48k)
    length = 144_160
    if len(signal) < length:
        signal = np.resize(signal, length)
    count, tail = divmod(len(signal), length)
    starts = [i * length for i in range(count)]
    if tail >= 16_000:
        starts.append(len(signal) - length)
    session = _session(DNSMOS_MODEL, cache)
    scores = []
    for start in starts:
        window = signal[None, start:start + length]
        raw = session.run(None, {"input_1": window})[0][0].astype(float)
        scores.append(np.polyval([
            [-0.08397278, -0.13166888, -0.06766283],
            [1.22083953, 1.60915514, 1.11546468],
            [0.00524390, -0.39604546, 0.04602535],
        ], raw))
    return dict(zip(DNSMOS, np.mean(scores, axis=0).tolist()))


# AECMOS_local/aecmos.py at 7e07e700. The 48 kHz model uses an odd FFT,
# a periodic Hann window and librosa's default Slaney frequency scale.
FFT, HOP = 1537, 768


@cache
def _mel_filters():
    # Slaney's scale is linear to 1 kHz, then 27 bins from 1 to 6.4 kHz.
    log_step = math.log(6.4) / 27
    mel = np.linspace(0, 15 + math.log(RATE / 2000) / log_step, 162)
    edges = np.where(mel < 15, mel * (1000 / 15), 1000 * np.exp((mel - 15) * log_step))
    hz = np.fft.rfftfreq(FFT, 1 / RATE)
    ramps = (hz - edges[:-1, None]) / np.diff(edges)[:, None]
    bands = np.maximum(0, np.minimum(ramps[:-1], 1 - ramps[1:]))
    return (bands * (2 / (edges[2:] - edges[:-2]))[:, None]).astype(np.float32)


def _mel(samples):
    signal = np.pad(np.asarray(samples, dtype=np.float32) / 32768, FFT // 2)
    frames = np.lib.stride_tricks.sliding_window_view(signal, FFT)[::HOP]
    power = np.abs(np.fft.rfft(frames * np.hanning(FFT + 1)[:-1]).astype(np.complex64))**2
    mel = np.einsum("tf,mf->tm", power, _mel_filters())
    db = 10 * np.log10(np.maximum(mel, 1e-10))
    return (np.maximum(db - db.max(), -80) + 40) / 40


def score_aecmos(lpb_48k, mic_48k, enh_48k, cache=None):
    """Score aligned loopback, unprocessed mic and enhanced mic, in that order."""
    if not (len(lpb_48k) == len(mic_48k) == len(enh_48k) > 0):
        raise ValueError("AECMOS requires three aligned nonempty signals")
    features = np.stack([_mel(signal[:20 * RATE]) for signal in (lpb_48k, mic_48k, enh_48k)])
    session = _session(AECMOS_MODEL, cache)
    inputs = {"input": features[None], "h0": np.zeros((4, 1, 96), dtype=np.float32)}
    echo, deg = session.run(None, inputs)[0].ravel()
    return dict(aecmos_echo=float(echo), aecmos_deg=float(deg))


def score(raw, playout, cache=None):
    """Keep digital rail hits visible even where removing the pilot reduces a peak."""
    clicks, buzz = artifacts(playout)
    return dict(clicks=clicks, buzz_ms=buzz, true_peak_dbtp=true_peak(raw),
                clipped_samples=int(np.count_nonzero((raw <= -32767) | (raw >= 32767))),
                loudness_lufs=loudness(playout), **score_dnsmos(playout, cache))


def validate(section):
    """Reject partial triples, missing measurements and non-finite scores."""
    for key in METRICS:
        if key not in section:
            raise ValueError(f"missing {key}")
        value = section[key]
        if key in ("clicks", "clipped_samples"):
            valid = type(value) is int and value >= 0
        elif value is None:
            valid = key != "buzz_ms"
        else:
            valid = type(value) in (float, int) and math.isfinite(value) and (key != "buzz_ms" or value >= 0)
        if not valid:
            raise ValueError(f"invalid {key}")
    if len({section[key] is None for key in DNSMOS}) != 1:
        raise ValueError("incomplete DNSMOS triple")
