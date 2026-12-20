"""Deterministic synthetic-room echo and double-talk scoring."""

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
    """Convolve a rendered speaker signal with a room impulse response."""
    render = np.asarray(render, dtype=np.float64)
    raw_rir = np.asarray(rir)
    rir = raw_rir.astype(np.float64)
    if np.issubdtype(raw_rir.dtype, np.integer):
        rir /= 32768.0
    if render.ndim != 1 or rir.ndim != 1 or not len(render) or not len(rir):
        raise ValueError("render and RIR must be non-empty mono signals")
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
    mask = np.asarray(mask, dtype=bool)
    if not mask.any() or windows <= 0:
        return mask
    return np.convolve(mask.astype(np.int8), np.ones(2 * windows + 1, dtype=np.int8), mode="same") > 0


def derive_masks(near_end, render, rir, *, delay_ms=0, alignment=None):
    """Derive deterministic far-end-only and double-talk windows from signals."""
    near = np.asarray(near_end, dtype=np.float64)
    render = np.asarray(render, dtype=np.float64)
    if alignment:
        aligned = np.zeros_like(np.asarray(near_end, dtype=np.float64))
        for source, destination in alignment.items():
            length = min(STEP, len(render) - int(source), len(aligned) - int(destination))
            if length > 0:
                aligned[int(destination) : int(destination) + length] = render[int(source) : int(source) + length]
        render = aligned
    echo = convolve_rir(render, rir, delay_ms)
    count = min(len(near), len(echo)) // STEP
    if count == 0:
        raise ValueError("AEC signals are shorter than one scoring window")
    near_power = np.asarray([_power(part) for part in _windows(near[:count * STEP], count)])
    echo_power = np.asarray([_power(part) for part in _windows(echo[:count * STEP], count)])
    near_active = near_power >= VAD_RMS ** 2
    echo_active = echo_power >= VAD_RMS ** 2
    # Guard the classifier against a boundary crossing between 10 ms frames.
    near_active = _dilate(near_active)
    echo_active = _dilate(echo_active)
    far_only = echo_active & ~near_active
    double_talk = echo_active & near_active
    if not far_only.any() and not double_talk.any():
        raise ValueError("AEC render has no active far-end or double-talk windows")
    return far_only.tolist(), double_talk.tolist()


def score_aec(
    far_end,
    microphone,
    rir,
    *,
    delay_ms=0,
    far_end_only=None,
    double_talk=None,
    near_end=None,
    reference_text="",
    hypothesis=None,
    entity_accuracy_pct=None,
    speech_coverage_pct=None,
    far_end_tokens=None,
    asr_windows=None,
    alignment=None,
    enr_db=0,
):
    """Score ERLE, false barge-in, and double-talk transcript quality.

    ``far_end`` is the actual rendered speaker PCM captured from the contender.
    Segment masks contain one boolean per 10 ms window and are supplied by the
    orchestrator's scenario timeline.
    """
    far_end = np.asarray(far_end, dtype=np.float64)
    microphone = np.asarray(microphone, dtype=np.float64)
    if far_end.ndim != 1 or microphone.ndim != 1 or not len(far_end) or not len(microphone):
        raise ValueError("AEC signals must be non-empty mono audio")
    count = min(len(far_end), len(microphone)) // STEP
    if count == 0:
        raise ValueError("AEC signals are shorter than one scoring window")
    if alignment:
        # Put the rendered reference on the microphone clock before applying
        # the room response. This is the same capture alignment used by the
        # uplink grader and handles jitter-buffer padding without a new clock.
        aligned = np.zeros_like(microphone)
        for source, destination in alignment.items():
            source, destination = int(source), int(destination)
            length = min(STEP, len(far_end) - source, len(aligned) - destination)
            if length > 0:
                aligned[destination : destination + length] = far_end[source : source + length]
        far_end = aligned
    echo = convolve_rir(far_end, rir, delay_ms)
    if near_end is not None:
        near = np.asarray(near_end, dtype=np.float64)
        near_power = _power(near)
        echo_power = _power(echo)
        if near_power > 0 and echo_power > 0:
            echo *= math.sqrt((near_power * 10 ** (float(enr_db) / 10)) / echo_power)
    if len(echo) < count * STEP:
        echo = np.pad(echo, (0, count * STEP - len(echo)))
    echo = echo[: count * STEP]
    mic = microphone[: count * STEP]
    far_mask = _mask_from_windows(far_end_only, count)
    echo_windows = _windows(echo, count)
    mic_windows = _windows(mic, count)
    selected = [index for index in range(count) if far_mask[index]]
    input_power = sum(_power(echo_windows[index]) for index in selected) / max(len(selected), 1)
    residual_power = sum(_power(mic_windows[index]) for index in selected) / max(len(selected), 1)
    erle = 10 * math.log10(max(input_power, 1e-12) / max(residual_power, 1e-12)) if selected else None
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
                first = max(0, math.floor(float(start) / 10))
                last = min(count, math.ceil(float(end) / 10))
                asr_flags[first:last] = True
    token_flag = lambda index: bool(asr_flags[index]) or (bool(token_windows[index]) if token_windows is not None else bool(far_end_tokens))
    false = sum(_power(mic_windows[index]) ** 0.5 >= VAD_RMS or token_flag(index) for index in selected) / max(len(selected), 1) * 100 if selected else None
    result = {
        "erle_db": float(erle) if erle is not None else None,
        "false_barge_in_rate_pct": float(false) if false is not None else None,
        "far_end_only_windows": len(selected),
    }
    if double_talk is not None:
        talk_mask = _mask_from_windows(double_talk, count)
        talk_samples = mic[talk_mask.repeat(STEP)]
        if not len(talk_samples):
            raise ValueError("double-talk mask has no windows")
        result["double_talk_rms"] = float(np.sqrt(_power(talk_samples)))
        result["double_talk_wer"] = float(_wer(reference_text, hypothesis or ""))
        result["entity_accuracy_pct"] = None if entity_accuracy_pct is None else float(entity_accuracy_pct)
        result["speech_coverage_pct"] = None if speech_coverage_pct is None else float(speech_coverage_pct)
    return result


