"""Pure aligned-signal DSP for synthetic-room echo and AEC scoring."""

import math

import numpy as np

RATE = 48_000
STEP = RATE // 100
VAD_RMS = 32.0


def convolve_rir(render, rir, delay_ms=0):
    """Convolve an aligned rendered signal with a room impulse response."""
    render = np.asarray(render, dtype=np.float64)
    raw_rir = np.asarray(rir)
    rir = raw_rir.astype(np.float64)
    if render.ndim != 1 or rir.ndim != 1 or not len(render) or not len(rir):
        raise ValueError("render and RIR must be non-empty mono signals")
    if np.issubdtype(raw_rir.dtype, np.integer):
        rir /= 32768.0
    if type(delay_ms) not in (int, float) or not math.isfinite(delay_ms) or delay_ms < 0:
        raise ValueError("invalid acoustic delay")
    delay = round(delay_ms * RATE / 1000)
    size = len(render) + len(rir) - 1
    fft_size = 1 << (size - 1).bit_length()
    result = np.fft.irfft(np.fft.rfft(render, fft_size) * np.fft.rfft(rir, fft_size), fft_size)[:size]
    return np.pad(result, (delay, 0))


def window_power(samples):
    """Return mean square per complete 10 ms PCM window."""
    samples = np.asarray(samples, dtype=np.float64)
    return np.mean(samples[:len(samples) // STEP * STEP].reshape(-1, STEP) ** 2, axis=1)


def synthesize_echo(render, rir, delay_ms, near_end, enr_db):
    """Calibrate the delayed room response using each signal's active power."""
    if type(enr_db) not in (int, float) or not math.isfinite(enr_db):
        raise ValueError("invalid echo-to-near-end ratio")
    if type(delay_ms) not in (int, float) or delay_ms >= len(render) / 48:
        raise ValueError("acoustic delay outside scoring interval")
    echo = convolve_rir(render, rir, delay_ms)[:len(render)]
    near_power = window_power(near_end)
    echo_power = window_power(echo)
    near_active = near_power[near_power >= VAD_RMS**2]
    echo_active = echo_power[echo_power >= VAD_RMS**2]
    if not len(echo_active) and echo_power.size and echo_power.max() > 0:
        # A quiet RIR may put the entire uncalibrated echo below the PCM
        # floor. Apply the same floor relative to peak window RMS.
        echo_active = echo_power[echo_power >= echo_power.max() * (VAD_RMS / 32768)**2]
    if not len(near_active) or not len(echo_active):
        raise ValueError("AEC calibration requires active near-end and echo audio")
    return echo * math.sqrt(near_active.mean() / echo_active.mean()) * 10 ** (enr_db / 20)


def derive_masks(near_end, echo):
    """Classify caller ticks independently of microphone loss or suppression."""
    near = window_power(near_end) >= VAD_RMS**2
    far = window_power(echo) >= VAD_RMS**2
    far_only, talk = far & ~near, far & near
    _check_masks(far_only, talk)
    return near, far_only, talk


def _check_masks(far_only, talk):
    if not far_only.any():
        raise ValueError("AEC requires far-end-only windows")
    if not talk.any():
        raise ValueError("AEC requires double-talk windows")


def score_aec(echo, microphone, far_only, talk, token_ticks):
    """Score the calibrated echo and microphone over their shared caller masks."""
    _check_masks(far_only, talk)
    mic_power = window_power(microphone)
    active = mic_power >= VAD_RMS**2
    residual = far_only & active
    triggers = residual.copy()
    for tick in token_ticks:
        if 0 <= tick < len(triggers):
            triggers[tick] = True
    input_power = window_power(echo)[far_only].mean()
    residual_power = mic_power[far_only].mean()
    return {
        "erle_db": 10 * math.log10(input_power / max(residual_power, 1e-12)),
        "false_barge_in_rate_pct": float(triggers[far_only].mean() * 100),
        "far_end_only_windows": int(far_only.sum()),
        "double_talk_rms": math.sqrt(mic_power[talk].mean()),
        "speech_coverage_pct": float(active[talk].mean() * 100),
    }, residual
