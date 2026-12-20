"""Voice conversation scoring and atomic evidence output."""

import argparse
import json
import math
import os
import re
import subprocess
import tempfile
import wave
from pathlib import Path

import numpy as np

from .. import audio
from .model import transcribe
from .report import EPOCH, SCHEMA_VERSION, SUITE, serialize
from .rir import derive_masks, score_aec

RATE = 48_000
DEFAULT_PILOT_SEED = 1
DEFAULT_PILOT_AMPLITUDE = 400
WORD = re.compile(r"[a-z0-9]+(?:'[a-z0-9]+)?")


def normalize(text):
    """Normalize transcript text for deterministic word scoring."""
    return WORD.findall(str(text).lower())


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


def _project_caller_grid(samples, clock_rel_ms, *, start_ms=0.0, count=None):
    """Project a capture onto the uniform 48 kHz caller grid, leaving gaps silent."""
    samples = np.asarray(samples)
    clock = np.asarray(clock_rel_ms, dtype=np.float64)
    if len(samples) != len(clock):
        raise ValueError("capture and clock lengths differ")
    if count is None:
        count = max(0, math.ceil((float(clock[-1]) - start_ms) * 48)) if len(clock) else 0
    if count < 0 or type(count) is not int:
        raise ValueError("invalid caller grid length")
    projected = np.zeros(count, dtype=np.float64)
    if not len(samples) or not count:
        return projected
    times = np.arange(count, dtype=np.float64) / 48 + float(start_ms)
    values = samples.astype(np.float64)
    # A timestamp discontinuity is an absent capture interval. Interpolate only
    # inside each continuous run so the gap cannot smear either signal across it.
    expected = 1 / 48
    breaks = np.flatnonzero(np.diff(clock) > expected * 1.5) + 1
    for begin, end in zip(np.r_[0, breaks], np.r_[breaks, len(clock)]):
        segment = clock[begin:end]
        if not len(segment):
            continue
        first = max(0, math.ceil((segment[0] - start_ms) * 48))
        last = min(count, math.floor((segment[-1] - start_ms) * 48) + 1)
        if first < last:
            projected[first:last] = np.interp(times[first:last], segment, values[begin:end])
    return projected


def to_caller_ms(mic_clock_ms, observed_latency):
    """Map microphone clock values to caller time by subtracting observed latency."""
    clock = np.asarray(mic_clock_ms, dtype=np.float64)
    values = [float(value) for value in observed_latency if value is not None and math.isfinite(float(value))]
    latency = float(np.median(values)) if values else 0.0
    return clock - latency


def _alignment(reference, capture, clock):
    """Return the pilot alignment shared by every voice scoring path."""
    reference = np.asarray(reference, dtype=np.int16)
    capture = np.asarray(capture, dtype=np.int16)
    matches = audio.locate(reference, capture, clock) if len(capture) else {}
    latency = [None] * math.ceil(len(reference) / audio.STEP)
    for sample, position in matches.items():
        if sample // audio.STEP < len(latency):
            latency[sample // audio.STEP] = float(clock[position] - sample / 48)
    return matches, latency


def _transcript_words(result):
    """Group BPE ASR tokens into words while retaining each word start time."""
    if not isinstance(result, dict):
        return []
    tokens, timestamps = result.get("tokens", []), result.get("timestamps", [])
    if not isinstance(tokens, list) or not isinstance(timestamps, list) or len(tokens) != len(timestamps):
        return []
    words = []
    current, start = [], None
    for token, stamp in zip(tokens, timestamps):
        if type(stamp) not in (int, float) or not math.isfinite(stamp):
            continue
        token = str(token)
        begins = token.startswith(("▁", " "))
        piece = token.lstrip("▁ ")
        if begins and current:
            words.append(("".join(current), float(start) * 1000))
            current = []
        if start is None or begins:
            start = float(stamp)
        current.append(piece)
    if current:
        words.append(("".join(current), float(start) * 1000))
    return words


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


def _speech_coverage(reference, captured, clock, latency, corpus=None, active=None):
    active = _activity(reference, corpus) if active is None else active
    if not active.any():
        return 100.0
    received = 0
    total = 0
    for sample in range(0, len(reference), audio.STEP):
        if active[sample : sample + audio.STEP].mean() < 0.5:
            continue
        total += 1
        if sample // audio.STEP < len(latency) and latency[sample // audio.STEP] is not None:
            received += 1
    return 100 * received / max(total, 1)


def _entities(corpus):
    if isinstance(corpus, dict):
        if "transcript" in corpus or "text" in corpus:
            return corpus.get("transcript", corpus.get("text", "")), corpus.get("entities", corpus.get("high_stakes_entities", [])), corpus.get("speech_activity", corpus.get("speech_windows_ms"))
        corpus = corpus.get("turns", corpus.get("utterances", []))
    if not isinstance(corpus, list):
        corpus = [corpus]
    text, entities, activity = [], [], None
    for turn in corpus:
        if not isinstance(turn, dict):
            text.append(str(turn))
            continue
        text.append(turn.get("transcript", turn.get("text", "")))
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


def _asr_windows(result, mapper=None):
    """Convert timestamped ASR tokens to 10 ms false-barge windows."""
    if not isinstance(result, dict):
        return []
    windows = []
    for token, timestamp in _transcript_words(result):
        start = mapper(timestamp) if mapper else timestamp
        windows.append({"start_ms": float(start), "end_ms": float(start) + 10, "tokens": [token]})
    return windows


def _cancel_matches(capture, reference, matches, corpus):
    clean = np.asarray(capture, dtype=np.int32).copy()
    seed, amplitude = _pilot_config(corpus)
    pilot = _pilot(len(reference), seed, amplitude)
    for sample, position in matches.items():
        length = min(audio.STEP, len(reference) - sample, len(clean) - position)
        clean[position : position + length] -= pilot[sample : sample + length]
    return np.clip(clean, -32768, 32767).astype(np.int16)


def _wire_rows(path):
    """Read strict monotonic cumulative downlink byte samples."""
    rows = []
    previous = None
    for line in Path(path).read_text().splitlines():
        row = json.loads(line)
        timestamp = row.get("timestamp_ms", row.get("time_ms", row.get("capture_ms")))
        if type(timestamp) not in (int, float) or not math.isfinite(timestamp) or (previous is not None and timestamp < previous):
            raise ValueError("invalid wire byte timestamp")
        previous = timestamp
        if type(row.get("down_bytes")) is not int or row["down_bytes"] < 0:
            raise ValueError("wire series requires non-negative cumulative down_bytes")
        rows.append((float(timestamp), row))
    if not rows:
        raise ValueError("wire byte series is empty")
    return rows


def _wire_value(row, direction="down"):
    """Extract the pinned cumulative direction counter."""
    value = row.get(f"{direction}_bytes")
    if type(value) is not int or value < 0:
        raise ValueError("invalid wire byte count")
    return value


def _wire_delta(path, start_ms, end_ms=None, direction="down"):
    """Interpolate a cumulative direction counter at both clock boundaries."""
    rows = _wire_rows(path)
    points = [(time, _wire_value(row, direction)) for time, row in rows]
    if any(right < left for (_, left), (_, right) in zip(points, points[1:])):
        raise ValueError("wire byte counter decreases")

    def interpolate(time):
        if time < points[0][0] or time > points[-1][0]:
            raise ValueError("wire byte series does not cover requested interval")
        if time == points[0][0]:
            return float(points[0][1])
        if time == points[-1][0]:
            return float(points[-1][1])
        for (left_time, left), (right_time, right) in zip(points, points[1:]):
            if left_time <= time <= right_time:
                if right_time == left_time:
                    return float(right)
                fraction = (time - left_time) / (right_time - left_time)
                return left + fraction * (right - left)
        raise AssertionError("wire interpolation failed")

    end_ms = points[-1][0] if end_ms is None else end_ms
    if end_ms < start_ms:
        raise ValueError("wire byte interval is reversed")
    return max(0, round(interpolate(end_ms) - interpolate(start_ms)))


def _barge_in_metrics(capture, clock, onset_ms, wire_series=None, origin_ms=0):
    """Measure speaker stop and residual speech on 10 ms RMS windows."""
    if type(onset_ms) not in (int, float) or not math.isfinite(onset_ms):
        raise ValueError("invalid barge-in onset timestamp")
    samples = np.asarray(capture, dtype=np.int32)
    if len(samples) != len(clock):
        raise ValueError("barge-in capture and clock lengths differ")
    clock = np.asarray(clock, dtype=np.float64) + float(origin_ms)
    if len(clock) and np.any(np.diff(clock) <= 0):
        raise ValueError("barge-in clock is not strictly increasing")
    windows = []
    if len(clock) and clock[-1] >= onset_ms:
        count = math.ceil((clock[-1] - onset_ms) / 10) + 1
        for index in range(count):
            start_time = float(onset_ms + index * 10)
            end_time = start_time + 10
            selected = np.flatnonzero((clock >= start_time) & (clock < end_time))
            if len(selected):
                rms = float(np.sqrt(np.mean(samples[selected].astype(np.float64) ** 2)))
            else:
                # Missing timestamp intervals are measured as silence.
                rms = 0.0
            windows.append((start_time, end_time, rms))
    floor = 32.0
    sustained = 10
    silence_index = None
    for index in range(len(windows) - sustained + 1):
        if all(item[2] < floor for item in windows[index : index + sustained]):
            silence_index = index
            break
    if silence_index is None:
        stop = None
        leak = None
    else:
        silence_start = max(onset_ms, windows[silence_index][0])
        stop = float(silence_start - onset_ms)
        residual = [item for item in windows[silence_index:] if item[2] >= floor]
        leak = float(len(residual) * 10)
    metrics = {
        "barge_in_stop_ms": stop,
        "barge_in_post_stop_leak_ms": leak,
        "post_interrupt_wire_bytes": None,
        "post_interrupt_tail_wire_bytes": None,
    }
    if wire_series is not None:
        if stop is not None:
            metrics["post_interrupt_wire_bytes"] = _wire_delta(wire_series, onset_ms, onset_ms + stop)
        metrics["post_interrupt_tail_wire_bytes"] = _wire_delta(wire_series, onset_ms)
    return metrics


def _word_times(corpus, count, duration_ms):
    values = corpus.get("word_timestamps_ms") if isinstance(corpus, dict) else None
    if isinstance(values, list) and len(values) == count:
        result = []
        for value in values:
            if isinstance(value, dict):
                value = value.get("start_ms", value.get("start"))
            if type(value) not in (int, float) or not math.isfinite(value):
                raise ValueError("invalid corpus word timestamp")
            result.append(float(value))
        return result
    if not count:
        return []
    return [(index + 0.5) * duration_ms / count for index in range(count)]


def _rebind_scores(expected, text, latency, reference, rebind_ms, metadata, corpus, result, matches, to_caller=None):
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
    hyp_words = normalize(text)
    timestamps = result.get("timestamps", []) if isinstance(result, dict) else []
    tokens = result.get("tokens", []) if isinstance(result, dict) else []
    timestamped_words = []
    if len(timestamps) == len(tokens) and tokens:
        timestamped_words = _transcript_words(result)
    elif len(timestamps) == len(hyp_words):
        timestamped_words = [
            (word, float(to_caller_ms([float(stamp) * 1000], latency)[0]) if to_caller else float(stamp) * 1000)
            for word, stamp in zip(hyp_words, timestamps)
        ]
    if timestamped_words:
        points = sorted((capture_pos / 48, ref_sample / 48) for ref_sample, capture_pos in matches.items())
        def reference_time(capture_time):
            if not points:
                return capture_time
            mapped = float(np.interp(capture_time, [point[0] for point in points], [point[1] for point in points]))
            return float(to_caller(mapped) if to_caller else mapped)
        hyp_window = [word for word, stamp in timestamped_words if lo <= reference_time(stamp) <= hi]
    else:
        if hyp_words:
            raise ValueError("rebind scoring requires timestamped hypothesis words")
        hyp_window = []
    expected_window = [words[i] for i in selected]
    return lost, word_error_rate(" ".join(expected_window), " ".join(hyp_window))


def _turn_intelligibility(corpus, text):
    turns = corpus.get("turns", corpus.get("utterances")) if isinstance(corpus, dict) else None
    if not isinstance(turns, list) or not turns:
        return 100.0 if word_error_rate(_entities(corpus)[0], text) <= 0.1 and _entity_accuracy(_entities(corpus)[1], text) == 100 else 0.0
    expected = [turn.get("transcript", turn.get("text", "")) if isinstance(turn, dict) else str(turn) for turn in turns]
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
    reference = np.asarray(reference, dtype=np.int16)
    reference = reference[: len(reference) // audio.BLOCK * audio.BLOCK]
    if not len(reference):
        raise ValueError("uplink reference is shorter than one 100 ms block")
    capture = np.asarray(capture, dtype=np.int16)
    clock, origin_ms = _clock(timestamps, len(capture))
    matches, latency = _alignment(reference, capture, clock)
    active = _activity(reference, corpus)
    clean = _cancel_matches(capture, reference, matches, corpus)
    expected, entities, _ = _entities(corpus)
    result = _hypothesis(clean, hypothesis, cache)
    text = result.get("text", "")
    silence, underruns = audio.interruptions(capture, clock, latency) if len(capture) else (100.0, 0)
    scores = {
        "wer": word_error_rate(expected, text),
        "entity_accuracy_pct": _entity_accuracy(entities, text),
        "speech_coverage_pct": float(_speech_coverage(reference, clean, clock, latency, corpus, active)),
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
    details = metadata or {}
    rebind = details.get("ip_rebind_ms", details.get("rebind_ms")) if isinstance(details, dict) else None
    if rebind is not None:
        if type(rebind) not in (int, float) or not math.isfinite(rebind) or rebind < 0:
            raise ValueError("invalid IP rebind timestamp")
        mapper = lambda value: float(to_caller_ms([value], latency)[0])
        lost, rebind_wer = _rebind_scores(expected, text, latency, reference, float(rebind), details, corpus, result, matches, mapper)
        scores["rebind_words_lost"] = int(lost)
        scores["rebind_wer"] = float(rebind_wer)
    return scores, {"latency_ms": latency, "matches": matches, "transcript": result, "clean": clean}


def score_downlink(reference, capture, clock, temp, *, burst_origin_ms=0, barge_in_onset_ms=None, wire_series=None, scenario="tts-burst", corpus=None, clock_origin_ms=0):
    """Score a faster-than-real-time TTS burst with the shared audio scorer."""
    corpus = corpus or {}
    reference = reference[: len(reference) // audio.BLOCK * audio.BLOCK]
    if not len(reference):
        raise ValueError("downlink reference is shorter than one 100 ms block")
    if isinstance(clock, tuple):
        clock, parsed_origin = clock
        clock_origin_ms = parsed_origin
    result, latency = audio.measure(reference, capture, clock, temp)
    active = _activity(reference, corpus)
    received = [tick for tick, value in enumerate(latency) if value is not None and active[tick * audio.STEP : (tick + 1) * audio.STEP].any()]
    result["ttfa_ms"] = float(latency[received[0]] + received[0] * 10 + clock_origin_ms - burst_origin_ms) if received else None
    result["speech_coverage_pct"] = float(_speech_coverage(reference, capture, clock, latency, corpus, active))
    if scenario == "barge-in":
        if barge_in_onset_ms is None:
            raise ValueError("barge-in scoring requires barge_in_onset_ms")
        onset = barge_in_onset_ms
        result.update(
            _barge_in_metrics(
                capture,
                clock,
                onset,
                wire_series,
                clock_origin_ms,
            )
        )
    else:
        result.update({"post_interrupt_wire_bytes": None, "barge_in_stop_ms": None, "barge_in_post_stop_leak_ms": None, "post_interrupt_tail_wire_bytes": None})
    return result, latency


def _write_conversation(reference, capture, output):
    count = max(len(reference), len(capture))
    left = np.pad(reference, (0, count - len(reference)))
    right = np.pad(capture, (0, count - len(capture)))
    with wave.open(str(output), "wb") as file:
        file.setparams((2, 2, RATE, 0, "NONE", ""))
        file.writeframes(np.column_stack((left, right)).astype("<i2").tobytes())


def _srt_time(seconds):
    milliseconds = max(0, round(seconds * 1000))
    hours, milliseconds = divmod(milliseconds, 3_600_000)
    minutes, milliseconds = divmod(milliseconds, 60_000)
    seconds, milliseconds = divmod(milliseconds, 1000)
    return f"{hours:02}:{minutes:02}:{seconds:02},{milliseconds:03}"


def _render_evidence(conversation, output, reference, hypothesis, report, duration_samples):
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
    text_path.write_text(f"1\n{_srt_time(0)} --> {_srt_time(duration)}\n{transcript}\n\n")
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
        ["ffmpeg", "-v", "error", "-i", str(conversation), "-filter_complex", graph, "-map", "[out]", "-map", "0:a", "-shortest", "-c:v", "libx264", "-c:a", "aac", "-movflags", "+faststart", str(output)],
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


def grade(reference_dir, capture_dir, output, *, cache=None):
    """Atomically grade a stamped corpus asset and captured audio directory."""
    reference_dir, capture_dir, output = map(Path, (reference_dir, capture_dir, output))
    output.parent.mkdir(parents=True, exist_ok=True)
    corpus = json.loads((reference_dir / "corpus.json").read_text())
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
    if not normalize(uplink_asset.get("transcript", "")):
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
        report = {"schema_version": SCHEMA_VERSION, "suite": SUITE, "epoch": EPOCH, "scenario": metadata.get("scenario", "clean"), "uplink": uplink, "entities": uplink_asset.get("entities", [])}
        caller_grid_count = None
        downlink_path = capture_dir / "downlink.wav"
        if downlink_path.exists():
            downlink_asset = _select_asset(corpus, metadata, "downlink_reply", "downlink_asset_id")
            down_ref_path = reference_dir / downlink_asset.get("path", downlink_asset.get("stamped_path", ""))
            down_ref = audio.read_wav(down_ref_path)
            down_clock_path = capture_dir / "downlink_timestamps.json"
            if not down_clock_path.exists():
                raise ValueError("downlink capture requires downlink_timestamps.json")
            down_capture = audio.read_wav(downlink_path)
            down_clock_data = json.loads(down_clock_path.read_text())
            down_meta = dict(metadata)
            burst_origin = down_meta.get("burst_origin_ms", down_meta.get("interrupt_ms", 0))
            if down_meta.get("scenario") == "barge-in":
                if "barge_in_onset_ms" not in down_meta:
                    raise ValueError("barge-in capture requires barge_in_onset_ms")
                down_meta["barge_in_onset_ms"] = down_meta["barge_in_onset_ms"]
            downlink, _ = score_downlink(
                down_ref,
                down_capture,
                _clock(down_clock_path, len(down_capture)),
                temp,
                burst_origin_ms=float(burst_origin),
                wire_series=wire if wire.exists() else None,
                scenario=metadata.get("scenario", "tts-burst"),
                corpus={**corpus, **downlink_asset},
                barge_in_onset_ms=down_meta.get("barge_in_onset_ms"),
                clock_origin_ms=float(down_clock_data.get("origin_ms", 0)),
            )
            report["downlink"] = downlink
        scenario = metadata.get("scenario", "clean")
        if scenario == "barge-in" and "downlink" not in report:
            raise ValueError("barge-in capture requires downlink.wav")
        if scenario == "aec":
            if metadata.get("render_tap") is not True:
                raise ValueError("AEC captures must declare a live render tap")
            if "downlink" not in report:
                raise ValueError("AEC capture requires downlink.wav as the live render tap")
            rir_asset = _select_asset(corpus, metadata, "rir", "rir_asset_id")
            rir_path = reference_dir / rir_asset.get("path", rir_asset.get("stamped_path", ""))
            microphone = capture.astype(np.float64)
            rir = audio.read_wav(rir_path)
            delay_ms = metadata.get("acoustic_delay_ms", 0)
            enr_db = metadata.get("enr_db", 0)
            mic_clock_rel, mic_origin = _clock(
                capture_dir / "timestamps.json" if (capture_dir / "timestamps.json").exists() else None,
                len(microphone),
            )
            render_clock_rel, render_origin = _clock(down_clock_path, len(down_capture))
            observed_latency = details["latency_ms"]
            caller_mic_clock = to_caller_ms(mic_clock_rel, observed_latency)
            # Absolute origins put independently captured clocks on the same
            # caller timeline. The uplink latency is removed once, by the
            # shared mapper above, so acoustic delay remains a DSP parameter.
            render_caller_clock = render_clock_rel + float(render_origin) - float(mic_origin)
            render_caller_clock = to_caller_ms(render_caller_clock, observed_latency)
            reference_clean = _unstamp(reference, uplink_corpus).astype(np.float64)
            render_reference = _unstamp(down_ref, {**corpus, **downlink_asset})
            render_matches, _ = _alignment(down_ref, down_capture, render_clock_rel)
            render_clean = _cancel_matches(down_capture, down_ref, render_matches, {**corpus, **downlink_asset}).astype(np.float64)
            count = max(
                len(reference_clean),
                math.ceil((float(caller_mic_clock[-1]) + 10) * 48) if len(caller_mic_clock) else 0,
                math.ceil((float(render_caller_clock[-1]) + 10) * 48) if len(render_caller_clock) else 0,
            )
            if count < audio.STEP:
                raise ValueError("AEC caller grid is empty")
            caller_grid_count = count
            near_grid = np.zeros(count, dtype=np.float64)
            near_grid[: len(reference_clean)] = reference_clean
            mic_grid = _project_caller_grid(microphone if len(microphone) else [], caller_mic_clock, count=count)
            render_grid = _project_caller_grid(render_clean, render_caller_clock, count=count)
            far_mask, talk_mask = derive_masks(near_grid, render_grid, rir, delay_ms=delay_ms, enr_db=enr_db)
            mask = np.asarray(talk_mask, dtype=bool)
            active_indices = np.flatnonzero(mask)
            if not len(active_indices):
                raise ValueError("derived double-talk mask has no active windows")
            active_near = np.asarray([np.sqrt(np.mean(near_grid[index * audio.STEP : (index + 1) * audio.STEP] ** 2)) >= 32 for index in range(len(mask))])
            if not isinstance(uplink_asset.get("word_timestamps_ms"), list):
                if np.any(active_near & ~mask):
                    raise ValueError("untimed AEC prompt is only valid when all near-end speech overlaps")
                words = normalize(_entities(uplink_asset)[0])
                selected = list(range(len(words)))
            else:
                words = normalize(_entities(uplink_asset)[0])
                if len(uplink_asset["word_timestamps_ms"]) != len(words):
                    raise ValueError("word_timestamps_ms must match transcript words")
                stamps = _word_times(uplink_asset, len(words), len(reference) * 1000 / RATE)
                selected = [index for index, stamp in enumerate(stamps) if 0 <= stamp < len(mask) * 10 and mask[int(stamp // 10)]]
            reference_text = " ".join(words[index] for index in selected)
            selected_set = set(selected)
            entities = []
            for entity in _entities(uplink_asset)[1]:
                entity_words = normalize(entity.get("text", "") if isinstance(entity, dict) else entity)
                # Keep an entity only when its contiguous span is wholly in talk.
                for first in range(len(words) - len(entity_words) + 1):
                    if words[first : first + len(entity_words)] == entity_words and set(range(first, first + len(entity_words))) <= selected_set:
                        entities.append(entity)
                        break
            transcript_words = _transcript_words(details["transcript"])
            selected_hyp = []
            for word, stamp in transcript_words:
                caller_stamp = float(to_caller_ms([stamp], observed_latency)[0])
                if 0 <= caller_stamp < len(mask) * 10 and mask[int(caller_stamp // 10)]:
                    selected_hyp.append(word)
            hypothesis = " ".join(selected_hyp) if transcript_words else details["transcript"].get("text", "")
            coverage = 100 * sum(np.sqrt(np.mean(mic_grid[index * audio.STEP : (index + 1) * audio.STEP] ** 2)) >= 32 for index in active_indices) / len(active_indices)
            caller_mapper = lambda value: float(to_caller_ms([value], observed_latency)[0])
            aec = score_aec(
                render_grid,
                mic_grid,
                rir,
                delay_ms=delay_ms,
                far_end_only=far_mask,
                double_talk=talk_mask,
                reference_text=reference_text,
                hypothesis=hypothesis,
                entity_accuracy_pct=_entity_accuracy(entities, hypothesis),
                speech_coverage_pct=coverage,
                asr_windows=_asr_windows(details["transcript"], caller_mapper),
                near_end=near_grid,
                enr_db=enr_db,
            )
            report["aec"] = aec
        (result_dir / "report.json").write_text(serialize(report))
        (result_dir / "transcript.json").write_text(json.dumps({"reference": _entities(uplink_asset)[0], "hypothesis": uplink["hypothesis"], "entities": uplink_asset.get("entities", [])}, indent=2) + "\n")
        with (result_dir / "voice-timeline.jsonl").open("w") as file:
            timeline_count = caller_grid_count // audio.STEP if caller_grid_count is not None else len(details["latency_ms"])
            for index in range(timeline_count):
                value = details["latency_ms"][index] if index < len(details["latency_ms"]) else None
                row = {"schema_version": SCHEMA_VERSION, "suite": SUITE, "epoch": EPOCH, "sample_10ms": index, "latency_ms": value, "matched": value is not None}
                if "downlink" in report and report["downlink"].get("barge_in_stop_ms") is not None:
                    barge = report["downlink"]
                    onset = float(metadata.get("barge_in_onset_ms", metadata.get("interrupt_ms", 0)))
                    stop = onset + barge["barge_in_stop_ms"]
                    row.update({"barge_in_onset_ms": onset, "barge_in_silence_start_ms": stop, "barge_in_stop_ms": barge["barge_in_stop_ms"], "barge_in_post_stop_leak_ms": barge["barge_in_post_stop_leak_ms"]})
                if "aec" in report:
                    far_only = bool(far_mask[index]) if index < len(far_mask) else None
                    talk = bool(talk_mask[index]) if index < len(talk_mask) else None
                    row.update({"aec_erle_db": report["aec"]["erle_db"], "aec_segment": "far-end-only" if far_only else ("double-talk" if talk else "inactive"), "aec_far_end_only": far_only, "aec_double_talk": talk, "aec_false_barge_in_rate_pct": report["aec"]["false_barge_in_rate_pct"]})
                file.write(json.dumps(row, allow_nan=False) + "\n")
        _write_conversation(reference, capture, result_dir / "conversation.wav")
        _render_evidence(result_dir / "conversation.wav", result_dir / "comparison.mp4", _entities(uplink_asset)[0], uplink["hypothesis"], report, max(len(reference), len(capture)))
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
