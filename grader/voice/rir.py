"""Pure aligned-signal DSP for synthetic-room echo and AEC scoring."""

import math
import re

import numpy as np

RATE = 48_000
STEP = RATE // 100
VAD_RMS = 32.0
WORD = re.compile(r"[a-z0-9]+(?:'[a-z0-9]+)?")


def _normalize(text):
    return WORD.findall(str(text).lower())


def _wer(reference, hypothesis):
    ref, hyp = _normalize(reference), _normalize(hypothesis)
    row = list(range(len(hyp) + 1))
    for i, expected in enumerate(ref, 1):
        current = [i]
        for j, actual in enumerate(hyp, 1):
            current.append(min(current[-1] + 1, row[j] + 1, row[j - 1] + (expected != actual)))
        row = current
    return row[-1] / max(len(ref), 1)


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


def _windows(samples, count=None):
    samples = np.asarray(samples, dtype=np.float64)
    count = len(samples) // STEP if count is None else count
    return [samples[index * STEP : (index + 1) * STEP] for index in range(count)]


def _power(samples):
    return float(np.mean(np.asarray(samples, dtype=np.float64) ** 2)) if len(samples) else 0.0


def _mask_from_windows(mask, count):
    if mask is None:
        return np.ones(count, dtype=bool)
    values = np.asarray(mask, dtype=bool)
    if len(values) != count:
        raise ValueError("AEC segment mask does not match audio")
    return values


def _dilate(mask, windows=2):
    values = np.asarray(mask, dtype=bool)
    if not values.any() or windows <= 0:
        return values
    radius = int(windows)
    result = np.zeros(len(values), dtype=bool)
    for index in np.flatnonzero(values):
        result[max(0, index - radius) : min(len(values), index + radius + 1)] = True
    return result


def synthesize_echo(render, rir, delay_ms=0, near_end=None, enr_db=0):
    """Convolve aligned render and calibrate echo power against active near-end windows."""
    echo = convolve_rir(render, rir, delay_ms)
    if near_end is None:
        return echo
    near = np.asarray(near_end, dtype=np.float64)
    if near.ndim != 1 or not len(near):
        raise ValueError("near-end reference must be a non-empty mono signal")
    count = min(len(near), len(echo)) // STEP
    if not count:
        raise ValueError("AEC signals are shorter than one scoring window")
    near_windows = _windows(near, count)
    echo_windows = _windows(echo, count)
    active = [index for index, part in enumerate(near_windows) if _power(part) >= VAD_RMS**2]
    if not active:
        active = list(range(count))
    near_power = sum(_power(near_windows[index]) for index in active) / len(active)
    echo_power = sum(_power(echo_windows[index]) for index in active) / len(active)
    if echo_power > 0 and near_power > 0:
        echo = echo * math.sqrt((near_power * 10 ** (float(enr_db) / 10)) / echo_power)
    return echo


def derive_masks(near_end, render, rir, *, delay_ms=0, alignment=None, enr_db=0):
    """Derive far-end-only and double-talk windows from already aligned signals."""
    near = np.asarray(near_end, dtype=np.float64)
    render = np.asarray(render, dtype=np.float64)
    if alignment:
        raise ValueError("render alignment must be projected before derive_masks")
    echo = synthesize_echo(render, rir, delay_ms, near, enr_db)
    count = min(len(near), len(echo)) // STEP
    if count == 0:
        raise ValueError("AEC signals are shorter than one scoring window")
    near_power = np.asarray([_power(part) for part in _windows(near, count)])
    echo_power = np.asarray([_power(part) for part in _windows(echo, count)])
    near_active = _dilate(near_power >= VAD_RMS**2)
    echo_active = _dilate(echo_power >= VAD_RMS**2)
    far_only = echo_active & ~near_active
    double_talk = echo_active & near_active
    if not far_only.any() and not double_talk.any():
        raise ValueError("AEC render has no active far-end or double-talk windows")
    return far_only.tolist(), double_talk.tolist()


def score_aec(
    far_end, microphone, rir, *, delay_ms=0, far_end_only=None, double_talk=None,
    near_end=None, reference_text="", hypothesis=None, entity_accuracy_pct=None,
    speech_coverage_pct=None, far_end_tokens=None, asr_windows=None, alignment=None,
    enr_db=0,
):
    """Score ERLE, false barge-in, and double-talk transcript quality."""
    far_end = np.asarray(far_end, dtype=np.float64)
    microphone = np.asarray(microphone, dtype=np.float64)
    if far_end.ndim != 1 or microphone.ndim != 1 or not len(far_end) or not len(microphone):
        raise ValueError("AEC signals must be non-empty mono audio")
    if alignment:
        raise ValueError("render alignment must be projected before score_aec")
    count = min(len(far_end), len(microphone)) // STEP
    if count == 0:
        raise ValueError("AEC signals are shorter than one scoring window")
    echo = synthesize_echo(far_end, rir, delay_ms, near_end, enr_db)
    if len(echo) < count * STEP:
        echo = np.pad(echo, (0, count * STEP - len(echo)))
    echo = echo[: count * STEP]
    mic = microphone[: count * STEP]
    far_mask = _mask_from_windows(far_end_only, count)
    echo_windows = _windows(echo, count)
    mic_windows = _windows(mic, count)
    selected = np.flatnonzero(far_mask)
    if not len(selected) and double_talk is not None:
        # A capture containing only overlap still needs a finite paired ERLE.
        selected = np.flatnonzero(np.asarray(double_talk, dtype=bool))
    input_power = sum(_power(echo_windows[index]) for index in selected) / max(len(selected), 1)
    residual_power = sum(_power(mic_windows[index]) for index in selected) / max(len(selected), 1)
    erle = 10 * math.log10(max(input_power, 1e-12) / max(residual_power, 1e-12)) if len(selected) else None
    token_windows = far_end_tokens if isinstance(far_end_tokens, (list, tuple)) and len(far_end_tokens) == count else None
    asr_flags = np.zeros(count, dtype=bool)
    if isinstance(asr_windows, (list, tuple)):
        for window in asr_windows:
            if isinstance(window, dict):
                start, end = window.get("start_ms"), window.get("end_ms", window.get("start_ms"))
                has_token = bool(window.get("tokens", window.get("text", "")))
            elif isinstance(window, (list, tuple)) and len(window) == 2:
                start, end, has_token = window[0], window[1], True
            else:
                continue
            if type(start) in (int, float) and type(end) in (int, float) and end >= start and has_token:
                asr_flags[max(0, math.floor(float(start) / 10)) : min(count, math.ceil(float(end) / 10))] = True
    token_flag = lambda index: bool(asr_flags[index]) or (bool(token_windows[index]) if token_windows is not None else bool(far_end_tokens))
    false = sum(_power(mic_windows[index]) ** 0.5 >= VAD_RMS or token_flag(index) for index in selected) / max(len(selected), 1) * 100 if len(selected) else None
    result = {
        "erle_db": float(erle) if erle is not None else None,
        "false_barge_in_rate_pct": float(false) if false is not None else None,
        "far_end_only_windows": int(len(selected)),
    }
    if double_talk is not None:
        talk_mask = _mask_from_windows(double_talk, count)
        talk_samples = mic[talk_mask.repeat(STEP)]
        if not len(talk_samples):
            raise ValueError("double-talk mask has no windows")
        result.update({
            "double_talk_rms": float(np.sqrt(_power(talk_samples))),
            "double_talk_wer": float(_wer(reference_text, hypothesis or "")),
            "entity_accuracy_pct": None if entity_accuracy_pct is None else float(entity_accuracy_pct),
            "speech_coverage_pct": None if speech_coverage_pct is None else float(speech_coverage_pct),
        })
    return result
