"""Voice conversation scoring and atomic evidence output."""

import argparse
import json
import math
import os
import re
import subprocess
import tempfile
import wave
from itertools import groupby
from pathlib import Path

import numpy as np

from .. import audio
from ..report import percentiles
from ..stamp import VOICE_MANIFEST
from .align import locate
from .model import ASR_MODEL_SHA256, transcribe
from .normalize import TEXT_NORMALIZER_VERSION, normalize as normalize_text, normalize_aligned
from .report import EPOCH, SCHEMA_VERSION, SUITE, serialize
from .rir import VAD_RMS, derive_masks, score_aec, synthesize_echo, window_power

RATE = 48_000
DEFAULT_PILOT_SEED = 1
DEFAULT_PILOT_AMPLITUDE = 400
# How far the reply's real start may stray from the epoch's locked lead over the caller.
FAR_LEAD_TOLERANCE_MS = 100


def normalize(text):
    """Normalize transcript text for deterministic word scoring."""
    return normalize_text(text)


def word_error_rate(reference, hypothesis):
    """Return word error rate as a fraction."""
    ref, hyp = normalize(reference), normalize(hypothesis)
    row = list(range(len(hyp) + 1))
    for i, expected in enumerate(ref, 1):
        current = [i]
        for j, actual in enumerate(hyp, 1):
            current.append(min(current[-1] + 1, row[j] + 1, row[j - 1] + (expected != actual)))
        row = current
    return row[-1] / max(len(ref), 1)


def _pilot(length, seed=DEFAULT_PILOT_SEED, amplitude=DEFAULT_PILOT_AMPLITUDE):
    return np.random.default_rng(seed).choice([-amplitude, amplitude], (length + 7) // 8).repeat(8)[:length]


def _pilot_config(corpus):
    return (
        int(corpus.get("pilot_seed", DEFAULT_PILOT_SEED)) if isinstance(corpus, dict) else DEFAULT_PILOT_SEED,
        int(corpus.get("pilot_amplitude", DEFAULT_PILOT_AMPLITUDE)) if isinstance(corpus, dict) else DEFAULT_PILOT_AMPLITUDE,
    )


def _resample(samples, source_rate=RATE):
    if source_rate == 16_000:
        return samples.astype(np.float32) / 32768
    if not len(samples):
        return np.empty(0, dtype=np.float32)
    kernel_x = np.arange(-12, 13, dtype=np.float64)
    kernel = np.sinc(kernel_x / 3) * np.hamming(len(kernel_x))
    kernel /= kernel.sum()
    filtered = np.convolve(samples.astype(np.float64), kernel, mode="same")
    count = round(len(samples) * 16_000 / source_rate)
    return np.interp(np.arange(count, dtype=np.float64) * 3, np.arange(len(filtered)), filtered).astype(np.float32) / 32768


def _clock(path, samples):
    """Parse a monotonic capture clock relative to its declared origin."""
    if path is None:
        return np.arange(samples, dtype=np.float64) / 48, 0.0
    data = json.loads(Path(path).read_text())
    origin = data.get("origin_ms")
    blocks = data.get("audio")
    if type(origin) not in (int, float) or not math.isfinite(origin) or not isinstance(blocks, list):
        raise ValueError("invalid voice timestamps")
    clock = np.empty(samples)
    if not samples:
        if blocks:
            raise ValueError("timestamps contain audio for an empty capture")
        return clock, float(origin)
    if not blocks or blocks[0].get("sample") != 0:
        raise ValueError("voice audio timestamps must start at sample zero")
    previous_time = None
    for index, block in enumerate(blocks):
        start = block.get("sample")
        end = blocks[index + 1].get("sample") if index + 1 < len(blocks) else samples
        capture = block.get("capture_ms")
        if (
            type(start) is not int
            or not 0 <= start < end <= samples
            or type(capture) not in (int, float)
            or not math.isfinite(capture)
            or (previous_time is not None and capture <= previous_time)
        ):
            raise ValueError("invalid voice audio timestamp range")
        previous_time = capture
        clock[start:end] = capture - origin + np.arange(end - start) / 48
    if not np.isfinite(clock).all() or np.any(np.diff(clock) <= 0):
        raise ValueError("voice audio clock is not strictly increasing")
    return clock, float(origin)


def _project_caller_grid(samples, clock, count):
    """Place 48 kHz samples at their nearest caller tick, leaving clock gaps silent."""
    if len(samples) != len(clock):
        raise ValueError("capture and clock lengths differ")
    positions = np.rint(clock * 48).astype(np.int64)
    inside = (positions >= 0) & (positions < count)
    projected = np.zeros(count, dtype=np.float64)
    projected[positions[inside]] = samples[inside]
    return projected


def to_caller_ms(clock, matches):
    """Remove observed transit time, holding edge latencies outside matched audio."""
    if not matches:
        return clock
    source, captured = np.array(sorted(matches.items())).T
    arrival = clock[captured]
    # Interpolating latency on the physical clock preserves missing time between
    # arrivals. Never clamp an unmatched prefix or tail to the first/last word.
    return clock - np.interp(clock, arrival, arrival - source / 48)


def _alignment(reference, capture, clock, corpus):
    """Return the alignment shared by every voice scoring path."""
    reference = np.asarray(reference, dtype=np.int16)
    capture = np.asarray(capture, dtype=np.int16)
    matches = locate(reference, _unstamp(reference, corpus), capture, clock) if len(capture) else {}
    latency = [None] * (len(reference) // audio.STEP)
    for sample, position in matches.items():
        latency[sample // audio.STEP] = float(clock[position] - sample / 48)
    return matches, latency


def _transcript_words(result, caller_clock):
    """Map each token to caller time and group BPE pieces by word onset."""
    tokens, stamps = result.get("tokens", []), result.get("timestamps", [])
    text = normalize(result["text"])
    if not tokens and len(stamps) == len(text):
        tokens = ["▁" + word for word in text]
    if len(tokens) != len(stamps) or (text and not tokens):
        raise ValueError("scoring requires timestamped hypothesis words")
    words, token_ticks = [], set()
    for token, stamp in zip(tokens, stamps):
        if type(stamp) not in (int, float) or not math.isfinite(stamp) or stamp < 0:
            raise ValueError("invalid hypothesis word timestamp")
        position = round(stamp * RATE)
        if not len(caller_clock):
            raise ValueError("ASR tokens without captured audio")
        start = float(caller_clock[min(position, len(caller_clock) - 1)])
        if token:
            token_ticks.add(round(start * 48) // audio.STEP)
        piece = token.lstrip("▁ ")
        if words and not token.startswith(("▁", " ")):
            word, onset = words[-1]
            words[-1] = (word + piece, onset)
        else:
            words.append((piece, start))
    expanded = []
    groups = normalize_aligned([word for word, _ in words])
    for group, (_, onset) in zip(groups, words):
        expanded.extend((token, onset) for token in group)
    return expanded, token_ticks


def _unstamp(samples, corpus):
    seed, amplitude = _pilot_config(corpus)
    pilot = _pilot(len(samples), seed, amplitude)
    return np.clip(np.asarray(samples, dtype=np.int32) - pilot, -32768, 32767).astype(np.int16)


def _activity(reference, corpus=None):
    """Find speech on the unstamped reference so pilot-only pauses stay silent."""
    reference = _unstamp(reference, corpus or {})
    windows = corpus.get("speech_windows_ms") if isinstance(corpus, dict) else None
    if isinstance(windows, list) and windows:
        active = np.zeros(len(reference), dtype=bool)
        for window in windows:
            if not isinstance(window, (list, tuple)) or len(window) != 2:
                raise ValueError("invalid speech window")
            start, end = window
            if type(start) not in (int, float) or type(end) not in (int, float) or not 0 <= start < end:
                raise ValueError("invalid speech window")
            first, last = round(start * RATE / 1000), round(end * RATE / 1000)
            active[max(0, first) : min(len(active), last)] = True
        return active
    energy = np.convolve(reference.astype(float) ** 2, np.ones(RATE // 100) / (RATE // 100), mode="same")
    return energy >= 32**2


def _active_steps(active):
    """Return which whole 10 ms steps are mostly speech."""
    return active[: len(active) // audio.STEP * audio.STEP].reshape(-1, audio.STEP).mean(axis=1) >= 0.5


def _speech_coverage(steps, latency):
    received = np.array([value is not None for value in latency])
    return 100 * received[steps].mean() if steps.any() else 100.0


def _interruptions(steps, captured, clock, latency):
    """Count quiet playout where the reference speaks, and each run of it.

    A stall belongs to the step it interrupts, so only pauses in the reference may be quiet.
    """
    known = [index for index, value in enumerate(latency) if value is not None]
    delay = np.interp(np.arange(len(steps)), known, [latency[index] for index in known]) if known else np.full(len(steps), clock[0] if len(clock) else 0)
    starts = np.maximum.accumulate(np.arange(len(steps)) * 10 + delay)
    length = round((starts[-1] + 10 - starts[0]) / 10)
    spoken = steps[np.searchsorted(starts, starts[0] + np.arange(length) * 10 + 5, side="right") - 1]
    if not spoken.any():
        return 0.0, 0
    ticks = np.rint((clock - starts[0]) * 48).astype(np.int64) // audio.STEP
    inside = (ticks >= 0) & (ticks < length)
    energy = np.bincount(ticks[inside], captured[inside].astype(float) ** 2, length)
    quiet = spoken & (energy < audio.STEP * VAD_RMS**2)
    return 100 * quiet.sum() / spoken.sum(), int(np.count_nonzero(np.diff(np.r_[False, quiet].astype(int)) > 0))


def _reference_text(asset):
    raw = asset.get("transcript", asset.get("text"))
    spoken = asset.get("normalized_transcript")
    if raw is not None and spoken is not None and normalize(raw) != normalize(spoken):
        raise ValueError("normalized_transcript does not match transcript")
    return spoken if spoken is not None else raw or ""


def _entities(corpus):
    if isinstance(corpus, dict):
        if "transcript" in corpus or "text" in corpus or "normalized_transcript" in corpus:
            return _reference_text(corpus), corpus.get("entities", corpus.get("high_stakes_entities", [])), corpus.get("speech_activity", corpus.get("speech_windows_ms"))
        corpus = corpus.get("turns", corpus.get("utterances", []))
    if not isinstance(corpus, list):
        corpus = [corpus]
    text, entities, activity = [], [], None
    for turn in corpus:
        if not isinstance(turn, dict):
            text.append(str(turn))
            continue
        text.append(_reference_text(turn))
        entities.extend(turn.get("entities", turn.get("high_stakes_entities", [])))
        activity = activity or turn.get("speech_activity", turn.get("speech_windows_ms"))
    return " ".join(text), entities, activity


def _entity_accuracy(entities, hypothesis):
    if not entities:
        return 100.0
    words = normalize(hypothesis)
    matched = 0
    for entity in entities:
        expected = normalize(entity.get("text", entity) if isinstance(entity, dict) else entity)
        matched += any(words[i : i + len(expected)] == expected for i in range(len(words) - len(expected) + 1))
    return 100 * matched / len(entities)


def _hypothesis(samples, supplied=None, cache=None):
    """Unit-test helper. Production grading never supplies a hypothesis."""
    if supplied is not None:
        return supplied if isinstance(supplied, dict) else {"text": str(supplied), "tokens": [], "timestamps": []}
    return transcribe(_resample(samples), cache)


def _cancel_matches(capture, reference, matches, corpus, *, fit_gain=False):
    clean = np.array(capture, dtype=np.float64)
    seed, amplitude = _pilot_config(corpus)
    pilot = _pilot(len(reference), seed, amplitude)
    whole = len(reference) // audio.STEP * audio.STEP
    cancelled = 0
    for sample, position in sorted(matches.items()):
        length = audio.STEP
        if sample + length == whole < len(reference):
            # The leftover under 10 ms earns no tick. Cancel it only where the
            # capture demonstrably continues the final matched step.
            stub = clean[position + length : position + length + len(reference) - whole]
            if len(stub) and audio.similarity(reference[whole : whole + len(stub)].astype(float), stub) >= 0.5:
                length += len(stub)
        # Steps that share a time-stretched crossfade must not subtract the pilot twice.
        shared = max(cancelled - position, 0)
        cancelled = position + length
        chunk = clean[position + shared : position + length]
        pattern = pilot[sample + shared : sample + length]
        # AEC and gain control can attenuate the injected pilot even in pauses.
        gain = (chunk @ pattern) / (pattern @ pattern) if fit_gain and amplitude and len(pattern) else 1
        chunk -= gain * pattern
    return np.clip(clean, -32768, 32767).astype(np.int16)


def _wire_bytes(path, onset, stop):
    """Interpolate the cumulative downlink counter at onset, stop and drain."""
    times, counts = [], []
    for line in Path(path).read_text().splitlines():
        row = json.loads(line)
        stamp = row.get("timestamp_ms", row.get("time_ms", row.get("capture_ms")))
        count = row.get("down_bytes")
        if type(stamp) not in (int, float) or not math.isfinite(stamp) or (times and stamp <= times[-1]):
            raise ValueError("invalid wire byte timestamp")
        if type(count) is not int or count < 0 or (counts and count < counts[-1]):
            raise ValueError("wire series requires non-decreasing cumulative down_bytes")
        times.append(stamp)
        counts.append(count)
    if not times or not times[0] <= onset <= times[-1] or (stop is not None and onset + stop > times[-1]):
        raise ValueError("wire byte series does not cover requested interval")
    initial = np.interp(onset, times, counts)
    through_stop = None if stop is None else round(np.interp(onset + stop, times, counts) - initial)
    return through_stop, round(counts[-1] - initial)


def _barge_in_metrics(capture, clock, onset_ms, wire_series=None, origin_ms=0):
    """Count only complete 10 ms windows on the speaker clock, including gaps."""
    if type(onset_ms) not in (int, float) or not math.isfinite(onset_ms) or onset_ms < 0:
        raise ValueError("invalid barge-in onset timestamp")
    relative = onset_ms - origin_ms
    if not len(clock) or not clock[0] <= relative <= clock[-1]:
        raise ValueError("barge-in onset outside speaker capture")
    elapsed = clock - relative
    length = round(elapsed[-1] * 48) + 1
    speaker = _project_caller_grid(capture, elapsed, length)
    active = window_power(speaker) >= VAD_RMS**2
    stop = leak = None
    leak_ticks = set()
    quiet = 0
    for index, audible in enumerate(active):
        quiet = 0 if audible else quiet + 1
        if quiet == 10:  # 100 ms sustained silence
            stop = (index + 1 - quiet) * 10
            leak_ticks = set(np.flatnonzero(active & (np.arange(len(active)) > index)))
            leak = len(leak_ticks) * 10
            break
    through_stop, tail = _wire_bytes(wire_series, onset_ms, stop) if wire_series is not None else (None, None)
    return {
        "barge_in_stop_ms": stop,
        "barge_in_post_stop_leak_ms": leak,
        "post_interrupt_wire_bytes": through_stop,
        "post_interrupt_tail_wire_bytes": tail,
    }, leak_ticks


def _word_times(corpus, count, duration_ms):
    values = corpus.get("word_timestamps_ms") if isinstance(corpus, dict) else None
    if values is not None:
        if not isinstance(values, list):
            raise ValueError("word_timestamps_ms must match normalized or raw transcript words")
        result = []
        for value in values:
            if isinstance(value, dict):
                value = value.get("start_ms", value.get("start"))
            if type(value) not in (int, float) or not math.isfinite(value):
                raise ValueError("invalid corpus word timestamp")
            result.append(float(value))
        if len(result) == count:
            return result
        groups = normalize_aligned(str(corpus.get("transcript", corpus.get("text", ""))).split())
        if len(result) != len(groups) or sum(map(len, groups)) != count:
            raise ValueError("word_timestamps_ms must match normalized or raw transcript words")
        return [stamp for stamp, group in zip(result, groups) for _ in group]
    if not count:
        return []
    return [(index + 0.5) * duration_ms / count for index in range(count)]


def _rebind_scores(expected, latency, reference, rebind_ms, metadata, corpus, transcript):
    window = float(metadata.get("rebind_window_ms", 500))
    if not math.isfinite(window) or window <= 0:
        raise ValueError("invalid rebind window")
    words = normalize(expected)
    times = _word_times(corpus, len(words), len(reference) * 1000 / RATE)
    lo, hi = rebind_ms - window / 2, rebind_ms + window / 2
    selected = [i for i, value in enumerate(times) if lo <= value <= hi]
    lost = 0
    for index in selected:
        sample = min(len(reference) - 1, max(0, round(times[index] * RATE / 1000)))
        tick = sample // audio.STEP
        if tick >= len(latency) or latency[tick] is None:
            lost += 1
    hyp_window = [word for word, stamp in transcript if lo <= stamp <= hi]
    expected_window = [words[i] for i in selected]
    return lost, word_error_rate(" ".join(expected_window), " ".join(hyp_window))


def _turn_intelligibility(corpus, text):
    turns = corpus.get("turns", corpus.get("utterances")) if isinstance(corpus, dict) else None
    if not isinstance(turns, list) or not turns:
        return 100.0 if word_error_rate(_entities(corpus)[0], text) <= 0.1 and _entity_accuracy(_entities(corpus)[1], text) == 100 else 0.0
    expected = [_reference_text(turn) if isinstance(turn, dict) else str(turn) for turn in turns]
    hyp = normalize(text)
    cursor = 0
    good = 0
    total_words = max(sum(len(normalize(item)) for item in expected), 1)
    for turn_index, item in enumerate(expected):
        size = round(len(normalize(item)) / total_words * len(hyp))
        part = hyp[cursor : cursor + size]
        cursor += size
        turn = turns[turn_index]
        entities = turn.get("entities", []) if isinstance(turn, dict) else []
        part_text = " ".join(part)
        good += word_error_rate(item, part_text) <= 0.1 and _entity_accuracy(entities, part_text) == 100
    return 100 * good / len(expected)


def score_uplink(reference, capture, corpus, *, hypothesis=None, timestamps=None, metadata=None, cache=None):
    """Score an uplink capture using pilot alignment and the offline ASR oracle."""
    stamped = np.asarray(reference, dtype=np.int16)
    if len(stamped) < audio.BLOCK:
        raise ValueError("uplink reference is shorter than one 100 ms block")
    reference = stamped[: len(stamped) // audio.STEP * audio.STEP]
    capture = np.asarray(capture, dtype=np.int16)
    clock, origin_ms = _clock(timestamps, len(capture))
    matches, latency = _alignment(reference, capture, clock, corpus)
    active = _activity(reference, corpus)
    steps = _active_steps(active)
    clean = _cancel_matches(capture, stamped, matches, corpus, fit_gain=(metadata or {}).get("scenario") == "aec")
    expected, entities, _ = _entities(corpus)
    result = _hypothesis(clean, hypothesis, cache)
    text = result.get("text", "")
    silence, underruns = _interruptions(steps, capture, clock, latency) if len(capture) else (100.0, 0)
    scores = {
        "wer": word_error_rate(expected, text),
        "entity_accuracy_pct": _entity_accuracy(entities, text),
        "speech_coverage_pct": float(_speech_coverage(steps, latency)),
        "audio_coverage_pct": 100 * sum(value is not None for value in latency) / max(len(latency), 1),
        "silence_pct": float(silence),
        "underruns": int(underruns),
        "post_interrupt_wire_bytes": None,
        "hypothesis": text,
    }
    scores["intelligible_turn_pct"] = float(_turn_intelligibility(corpus, text))
    if matches:
        active_matches = [(sample, position) for sample, position in matches.items() if active[sample : sample + audio.STEP].any()]
        if active_matches:
            final_sample, final_position = max(active_matches)
            scores["end_of_turn_ms"] = float(clock[final_position] - final_sample / 48)
        else:
            scores["end_of_turn_ms"] = None
    else:
        scores["end_of_turn_ms"] = None
    caller_clock = to_caller_ms(clock, matches)
    details = metadata or {}
    rebind = details.get("ip_rebind_ms", details.get("rebind_ms")) if isinstance(details, dict) else None
    words, token_ticks = [], set()
    if rebind is not None or details.get("scenario") == "aec":
        words, token_ticks = _transcript_words(result, caller_clock)
    if rebind is not None:
        if type(rebind) not in (int, float) or not math.isfinite(rebind) or rebind < 0:
            raise ValueError("invalid IP rebind timestamp")
        lost, rebind_wer = _rebind_scores(expected, latency, reference, float(rebind), details, corpus, words)
        scores["rebind_words_lost"] = int(lost)
        scores["rebind_wer"] = float(rebind_wer)
    return scores, {
        "latency_ms": latency, "matches": matches, "transcript": result, "clean": clean,
        "clock": caller_clock, "heard_ms": clock, "origin_ms": origin_ms, "words": words, "token_ticks": token_ticks,
    }


def score_downlink(reference, capture, clock, temp, *, burst_origin_ms=None, barge_in_onset_ms=None, wire_series=None, scenario="tts-burst", corpus=None, clock_origin_ms=0, leak_ticks=None):
    """Score a faster-than-real-time TTS burst with the shared audio scorer."""
    corpus = corpus or {}
    reference = reference[: len(reference) // audio.STEP * audio.STEP]
    if len(reference) < audio.BLOCK:
        raise ValueError("downlink reference is shorter than one 100 ms block")
    if not len(capture):
        raise ValueError("empty downlink capture")
    if burst_origin_ms is None:
        burst_origin_ms = clock_origin_ms
    if type(burst_origin_ms) not in (int, float) or not math.isfinite(burst_origin_ms):
        raise ValueError("invalid burst origin")
    matches, latency = _alignment(reference, capture, clock, corpus)
    active = _activity(reference, corpus)
    steps = _active_steps(active)
    matched = [value for value in latency if value is not None]
    silence, underruns = _interruptions(steps, capture, clock, latency)
    result = {
        "latency_ms": percentiles(matched),
        "visqol_mos": audio.visqol(reference, capture, matches, temp, speech=True),
        "speech_coverage_pct": float(_speech_coverage(steps, latency)),
        "audio_coverage_pct": 100 * len(matched) / len(latency),
        "silence_pct": float(silence),
        "underruns": underruns,
    }
    received = [tick for tick, value in enumerate(latency) if value is not None and active[tick * audio.STEP : (tick + 1) * audio.STEP].any()]
    result["ttfa_ms"] = float(latency[received[0]] + received[0] * 10 + clock_origin_ms - burst_origin_ms) if received else None
    if scenario == "barge-in":
        metrics, leaks = _barge_in_metrics(capture, clock, barge_in_onset_ms, wire_series, clock_origin_ms)
        result.update(metrics)
        if leak_ticks is not None:
            leak_ticks.update(leaks)
    else:
        result.update({"post_interrupt_wire_bytes": None, "barge_in_stop_ms": None, "barge_in_post_stop_leak_ms": None, "post_interrupt_tail_wire_bytes": None})
    return result, latency


def _write_clip(reference, capture, clock, output):
    """Write what was said on the left and what was heard on the right, on one clock.

    Late speech sounds late and a wait stays silent, whether or not the stack recorded it.
    """
    count = max(len(reference), round(clock[-1] * 48) + 1) if len(clock) else len(reference)
    left = np.pad(reference, (0, count - len(reference)))
    right = _project_caller_grid(capture, clock, count)
    with wave.open(str(output), "wb") as file:
        file.setparams((2, 2, RATE, 0, "NONE", ""))
        file.writeframes(np.column_stack((left, right)).astype("<i2").tobytes())
    return count


def _tick(index, latency, matched):
    """Return the timeline fields that both turns share."""
    return {"schema_version": SCHEMA_VERSION, "suite": SUITE, "epoch": EPOCH,
            "sample_10ms": index, "latency_ms": latency, "matched": matched}


def _srt_time(seconds):
    milliseconds = max(0, round(seconds * 1000))
    hours, milliseconds = divmod(milliseconds, 3_600_000)
    minutes, milliseconds = divmod(milliseconds, 60_000)
    seconds, milliseconds = divmod(milliseconds, 1000)
    return f"{hours:02}:{minutes:02}:{seconds:02},{milliseconds:03}"


def _render_evidence(conversation, output, reference, hypothesis, report, duration_samples, phases, offset_ms=0):
    """Render full-length waveforms with synced transcript and metric HUD."""
    duration = max(duration_samples, 1) / RATE
    text_path = output.parent.parent / "conversation.srt"
    uplink = report.get("uplink", report)
    entities = report.get("entities", [])
    entity_line = "entities: " + ("; ".join(("✓ " if _entity_accuracy([entity], hypothesis) == 100 else "✗ ") + str(entity) for entity in entities) if entities else "none")
    hud = (
        f"WER {uplink.get('wer', 0):.3f} | coverage {uplink.get('speech_coverage_pct', 0):.1f}% | "
        f"audio {uplink.get('audio_coverage_pct', 0):.1f}% | end {uplink.get('end_of_turn_ms') or 0:.1f} ms"
    )
    downlink = report.get("downlink")
    if isinstance(downlink, dict) and downlink.get("barge_in_stop_ms") is not None:
        hud += f" | barge stop {downlink['barge_in_stop_ms']:.1f} ms | leak {downlink.get('barge_in_post_stop_leak_ms') or 0:.1f} ms"
    aec = report.get("aec")
    if isinstance(aec, dict) and aec.get("erle_db") is not None:
        hud += f" | ERLE {aec['erle_db']:.1f} dB | false barge {aec.get('false_barge_in_rate_pct', 0):.1f}%"
    transcript = f"REFERENCE: {reference}\nHYPOTHESIS: {hypothesis}\n{entity_line}\n{hud}"
    with text_path.open("w") as file:
        start = 0
        for index, (phase, ticks) in enumerate(groupby(phases or [""]), 1):
            end = start + sum(1 for _ in ticks)
            begin = (start * 10 + offset_ms) / 1000 if start else 0
            until = duration if end >= len(phases) else (end * 10 + offset_ms) / 1000
            file.write(f"{index}\n{_srt_time(begin)} --> {_srt_time(until)}\n{transcript}\n{phase}\n\n")
            start = end
    subtitle_options = ""
    font = os.environ.get("GRADER_FONT")
    if font:
        subtitle_options = f":fontsdir='{Path(font).parent}':force_style='FontName=DejaVu Sans Mono'"
    graph = (
        "[0:a]channelsplit=channel_layout=stereo[left][right];"
        "[left]showwaves=s=640x360:mode=line:r=30[leftwave];"
        "[right]showwaves=s=640x360:mode=line:r=30[rightwave];"
        f"[leftwave][rightwave]hstack,subtitles='{text_path}'{subtitle_options}[out]"
    )
    subprocess.run(
        ["ffmpeg", "-v", "error", "-i", str(conversation), "-filter_complex", graph, "-map", "[out]", "-map", "0:a", "-shortest", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-movflags", "+faststart", str(output)],
        check=True,
    )


def _assets(corpus):
    assets = corpus.get("assets") if isinstance(corpus, dict) else None
    return assets if isinstance(assets, list) else []


def _select_asset(corpus, metadata, role, key):
    assets = _assets(corpus)
    asset_id = metadata.get(key) if isinstance(metadata, dict) else None
    choices = [item for item in assets if isinstance(item, dict) and item.get("role") == role]
    if asset_id is not None:
        choices = [item for item in choices if item.get("id") == asset_id]
    elif len(choices) != 1:
        raise ValueError(f"{role} asset ID is required when the corpus has multiple choices")
    if not choices:
        raise ValueError(f"corpus has no {role} asset {asset_id or ''}".strip())
    return choices[0]


def _check_capture_span(clock, active):
    """Reject a microphone recording that starts after or ends before the scored audio.

    Its missing ticks would project as silence, which scores as perfect echo cancellation.
    """
    first, last = np.flatnonzero(active)[[0, -1]]
    if not len(clock) or math.floor(clock[0] / 10) > first or math.floor(clock[-1] / 10) < last:
        raise ValueError("AEC uplink capture does not span every far-end and near-end tick")


def _check_far_lead(render, start_ms, far_lead_ms):
    """Require the reply to have led the caller by the epoch's locked interval."""
    if type(far_lead_ms) not in (int, float) or not math.isfinite(far_lead_ms):
        raise ValueError("invalid far_lead_ms")
    audible = np.flatnonzero(window_power(render) >= VAD_RMS**2)
    if not len(audible) or abs(audible[0] * 10 + start_ms + far_lead_ms) > FAR_LEAD_TOLERANCE_MS:
        raise ValueError(f"AEC reply did not start {far_lead_ms} ms before the caller")


def _double_talk_text(asset, transcript, near, talk):
    """Keep only words and whole entity occurrences within double-talk."""
    def in_talk(ms):
        tick = round(ms * 48) // audio.STEP
        return 0 <= tick < len(talk) and talk[tick]

    text, entities, _ = _entities(asset)
    words = normalize(text)
    if asset.get("word_timestamps_ms") is None:
        if np.any(near & ~talk):
            raise ValueError("partial double-talk requires word_timestamps_ms")
    else:
        selected = [in_talk(ms) for ms in _word_times(asset, len(words), len(talk) * 10)]

        def included(entity):
            phrase = normalize(entity["text"] if isinstance(entity, dict) else entity)
            width = len(phrase)
            return any(words[i:i + width] == phrase and all(selected[i:i + width])
                       for i in range(len(words) - width + 1))

        entities = [entity for entity in entities if included(entity)]
        text = " ".join(word for word, keep in zip(words, selected) if keep)
    hypothesis = " ".join(word for word, ms in transcript if in_talk(ms))
    return word_error_rate(text, hypothesis), _entity_accuracy(entities, hypothesis)


def grade(reference_dir, capture_dir, output, *, cache=None):
    """Atomically grade a stamped corpus asset and captured audio directory."""
    reference_dir, capture_dir, output = map(Path, (reference_dir, capture_dir, output))
    output.parent.mkdir(parents=True, exist_ok=True)
    corpus = json.loads((reference_dir / "corpus.json").read_text())
    if corpus.get("manifest_sha256") != VOICE_MANIFEST[1]:
        raise ValueError("voice fixture was not stamped from the pinned corpus manifest, so stamp it again")
    metadata_path = capture_dir / "metadata.json"
    metadata = json.loads(metadata_path.read_text()) if metadata_path.exists() else {}
    if not isinstance(metadata, dict):
        raise ValueError("capture metadata must be an object")
    uplink_asset = _select_asset(corpus, metadata, "caller_prompt", "uplink_asset_id")
    uplink_corpus = dict(corpus)
    uplink_corpus.update(uplink_asset)
    ref_path = reference_dir / uplink_asset.get("path", uplink_asset.get("stamped_path", ""))
    if not ref_path.is_file():
        raise FileNotFoundError(ref_path)
    if not normalize(_reference_text(uplink_asset)):
        raise ValueError("caller corpus asset is missing transcript metadata")
    capture_path = capture_dir / "audio.wav"
    reference, capture = audio.read_wav(ref_path), audio.read_wav(capture_path)
    wire = capture_dir / "wire_bytes_series.jsonl"
    with tempfile.TemporaryDirectory(dir=output.parent) as directory:
        temp = Path(directory)
        result_dir = temp / "result"
        result_dir.mkdir()
        uplink, details = score_uplink(
            reference,
            capture,
            uplink_corpus,
            timestamps=capture_dir / "timestamps.json" if (capture_dir / "timestamps.json").exists() else None,
            metadata=metadata,
            cache=cache,
        )
        provenance = dict(text_normalizer_version=TEXT_NORMALIZER_VERSION, asr_model_sha256=ASR_MODEL_SHA256, corpus_manifest_sha256=corpus["manifest_sha256"])
        report = dict(schema_version=SCHEMA_VERSION, suite=SUITE, epoch=EPOCH,
                      scenario=metadata.get("scenario", "clean"), uplink=uplink,
                      entities=uplink_asset.get("entities", []), **provenance)
        scenario = report["scenario"]
        downlink_path = capture_dir / "downlink.wav"
        if scenario in ("aec", "barge-in") and not downlink_path.exists():
            raise ValueError(f"{scenario} capture requires downlink.wav")
        if downlink_path.exists():
            asset = _select_asset(corpus, metadata, "downlink_reply", "downlink_asset_id")
            down_corpus = {**corpus, **asset}
            down_ref = audio.read_wav(reference_dir / asset.get("path", asset.get("stamped_path", "")))
            down_path = capture_dir / "downlink_timestamps.json"
            if not down_path.exists():
                raise ValueError("downlink capture requires downlink_timestamps.json")
            speaker = audio.read_wav(downlink_path)
            down_clock, down_origin = _clock(down_path, len(speaker))
            leaks = set()
            downlink, down_latency = score_downlink(
                down_ref, speaker, down_clock, temp, clock_origin_ms=down_origin,
                burst_origin_ms=metadata.get("burst_origin_ms"),
                wire_series=wire if wire.exists() else None, scenario=scenario, corpus=down_corpus,
                barge_in_onset_ms=metadata.get("barge_in_onset_ms"), leak_ticks=leaks,
            )
            if scenario == "aec":
                # The reply plays on whichever device feeds the room, not the shared speaker, so
                # its timing compares with no other row.
                downlink.update(latency_ms=None, ttfa_ms=None)
            report["downlink"] = downlink
            _write_clip(down_ref, speaker, down_clock, result_dir / "reply.wav")
            with (result_dir / "reply-timeline.jsonl").open("w") as file:
                for i, value in enumerate(down_latency):
                    # Like the report, `aec` says what arrived but not when.
                    file.write(json.dumps(_tick(i, None if scenario == "aec" else value, value is not None), allow_nan=False) + "\n")

        phases = []
        heard, heard_ms = capture, details["heard_ms"]
        if scenario in ("aec", "barge-in"):
            # Playout is already at the caller. Only received mic samples need
            # transit removed. With no mic clock, tick zero is the shared origin.
            origin = details["origin_ms"] if (capture_dir / "timestamps.json").exists() else down_origin
            speaker_clock = down_clock + (down_origin - origin)
            count = max(len(reference), round(speaker_clock[-1] * 48) + 1)
            if len(details["clock"]):
                count = max(count, round(details["clock"][-1] * 48) + 1)
            count = math.ceil(count / audio.STEP) * audio.STEP
            if scenario == "barge-in":
                heard, heard_ms = speaker, speaker_clock
                onset = metadata["barge_in_onset_ms"] - origin
                stop = downlink["barge_in_stop_ms"]
                silence = onset + stop if stop is not None else None
                first_tick = math.floor(onset / 10)
                for index in range(count // audio.STEP):
                    end = (index + 1) * 10
                    if end <= onset:
                        phases.append("pre")
                    elif silence is None or end <= silence:
                        phases.append("speaking")
                    else:
                        phases.append("leak" if index - first_tick in leaks else "silent")
            else:
                if metadata.get("render_tap") is not True:
                    raise ValueError("AEC captures must declare a live render tap")
                asset = _select_asset(corpus, metadata, "rir", "rir_asset_id")
                rir = audio.read_wav(reference_dir / asset.get("path", asset.get("stamped_path", "")))
                # Recover the matched capture positions from the shared audio
                # scorer rather than correlating the downlink a second time.
                matches = {
                    tick * audio.STEP: int(np.searchsorted(down_clock, tick * 10 + lag - 0.5 / 48))
                    for tick, lag in enumerate(down_latency) if lag is not None
                }
                clean = _cancel_matches(speaker, down_ref, matches, down_corpus, fit_gain=True)
                # The room still carries what the speaker played before the caller spoke.
                lead = max(0, math.ceil(-speaker_clock[0] * 48 / audio.STEP) * audio.STEP)
                render = _project_caller_grid(clean, speaker_clock + lead / 48, lead + count)
                if "far_lead_ms" in metadata:
                    _check_far_lead(render, -lead / 48, metadata["far_lead_ms"])
                near = np.pad(_unstamp(reference, uplink_corpus), (0, count - len(reference)))
                mic = _project_caller_grid(details["clean"], details["clock"], count)
                echo = synthesize_echo(render, rir, metadata.get("acoustic_delay_ms", 0),
                                       np.pad(near, (lead, 0)), metadata.get("enr_db", 0))[lead:]
                active, far, talk = derive_masks(near, echo)
                _check_capture_span(details["clock"], active | far)
                aec, residual = score_aec(echo, mic, far, talk, details["token_ticks"])
                aec["double_talk_wer"], aec["entity_accuracy_pct"] = _double_talk_text(
                    uplink_asset, details["words"], active, talk
                )
                report["aec"] = aec
                for i in range(len(talk)):
                    segment = "double-talk" if talk[i] else "far-end-only" if far[i] else "inactive"
                    phases.append("residual echo" if residual[i] else segment)
        (result_dir / "report.json").write_text(serialize(report))
        raw = uplink_asset.get("transcript", uplink_asset.get("text", uplink_asset.get("normalized_transcript", "")))
        transcript = dict(reference=raw, hypothesis=uplink["hypothesis"], entities=report["entities"], **provenance)
        (result_dir / "transcript.json").write_text(json.dumps(transcript, indent=2) + "\n")
        with (result_dir / "voice-timeline.jsonl").open("w") as file:
            latency = details["latency_ms"]
            for i in range(len(phases) or len(latency)):
                value = latency[i] if i < len(latency) else None
                row = _tick(i, value, value is not None)
                if scenario == "barge-in":
                    row.update(barge_in_phase=phases[i], barge_in_onset_ms=onset,
                               barge_in_silence_start_ms=silence, barge_in_stop_ms=stop,
                               barge_in_post_stop_leak_ms=downlink["barge_in_post_stop_leak_ms"])
                if scenario == "aec":
                    row.update(aec_erle_db=aec["erle_db"], aec_false_barge_in_rate_pct=aec["false_barge_in_rate_pct"],
                               aec_segment="far-end-only" if far[i] else phases[i],
                               aec_far_end_only=bool(far[i]), aec_double_talk=bool(talk[i]),
                               aec_residual_echo=bool(residual[i]))
                file.write(json.dumps(row, allow_nan=False) + "\n")
        duration = _write_clip(reference, heard, heard_ms, result_dir / "conversation.wav")
        _render_evidence(result_dir / "conversation.wav", result_dir / "comparison.mp4", _entities(uplink_asset)[0],
                         uplink["hypothesis"], report, duration, phases,
                         onset % 10 if scenario == "barge-in" else 0)
        if output.exists():
            raise ValueError("output already exists")
        result_dir.rename(output)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("reference", type=Path)
    parser.add_argument("capture", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--cache", type=Path)
    args = parser.parse_args()
    grade(args.reference, args.capture, args.output, cache=args.cache)


if __name__ == "__main__":
    main()
