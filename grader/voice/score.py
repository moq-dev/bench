"""Voice conversation scoring and atomic evidence output."""

import argparse
import json
import math
import tempfile
import wave
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from pathlib import Path

import numpy as np

from .. import audio, perceptual
from ..report import percentiles
from ..stamp import VOICE_MANIFEST
from .align import locate
from .model import ASR_MODEL_SHA256, transcribe
from .normalize import TEXT_NORMALIZER_VERSION, normalize as normalize_text, normalize_aligned, word_errors
from . import registry
from .report import EPOCH, SCHEMA_VERSION, SUITE, TURN_LOSS_MS, serialize
from .rir import VAD_RMS, derive_masks, score_aec, synthesize_echo, window_power

RATE = 48_000
# How far the reply's real start may stray from the epoch's locked lead over the caller.
FAR_LEAD_TOLERANCE_MS = 100


def normalize(text):
    """Normalize transcript text for deterministic word scoring."""
    return normalize_text(text)


def word_error_rate(reference, hypothesis):
    """Return word error rate as a fraction."""
    ref = normalize(reference)
    return len(word_errors(ref, normalize(hypothesis))) / max(len(ref), 1)


def _clock(path, samples, min_latency_ms=0):
    """Parse a monotonic capture clock relative to its declared origin."""
    if path is None:
        return np.arange(samples, dtype=np.float64) / 48, 0.0
    data = json.loads(Path(path).read_text())
    origin = data.get("origin_ms")
    blocks = data.get("audio")
    if type(origin) not in (int, float) or not math.isfinite(origin):
        raise ValueError("invalid voice timestamps")
    if blocks is None and "received" in data:
        data = {**data, "min_latency_ms": min_latency_ms}
        paced, _, _ = _receipt_clocks(data, samples)
        return paced, float(origin)
    if not isinstance(blocks, list):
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


def _receipt_clocks(data_or_path, samples):
    """Project raw agent chunk receipts onto arrival and one-times playback clocks.

    Agent adapters in Voice Epoch 4 only report when each decoded chunk reached the
    agent. This shared projection preserves the receiver's reorder/drop decision and
    applies the same real-time pacing formula to every non-device agent.
    """
    data = json.loads(Path(data_or_path).read_text()) if isinstance(data_or_path, (str, Path)) else data_or_path
    origin = data.get("origin_ms")
    chunks = data.get("received")
    if type(origin) not in (int, float) or not math.isfinite(origin) or not isinstance(chunks, list):
        raise ValueError("invalid voice receipts")
    if not samples:
        if chunks:
            raise ValueError("timestamps contain receipts for an empty capture")
        return np.empty(0), np.empty(0), float(origin)
    starts = [chunk.get("sample") for chunk in chunks]
    times = [chunk.get("received_ms") for chunk in chunks]
    if (not starts or starts[0] != 0 or any(type(start) is not int for start in starts)
            or any(start >= end for start, end in zip(starts, [*starts[1:], samples]))
            or starts[-1] >= samples
            or any(type(time) not in (int, float) or not math.isfinite(time) for time in times)):
        raise ValueError("invalid voice receipts")
    arrival_starts = np.maximum.accumulate(np.asarray(times, dtype=float)) - float(origin)
    widths = np.diff([*starts, samples])
    arrival = np.repeat(arrival_starts, widths)
    paced_starts = np.empty(len(starts), dtype=float)
    end = float("-inf")
    floor = data.get("min_latency_ms", 0)
    if type(floor) not in (int, float) or not math.isfinite(floor) or floor < 0:
        raise ValueError("invalid voice playout floor")
    for index, (start, received) in enumerate(zip(starts, arrival_starts, strict=True)):
        paced_starts[index] = max(received, end)
        if index == 0:
            paced_starts[index] += float(floor)
        end = paced_starts[index] + widths[index] / 48
    paced = np.repeat(paced_starts, widths) + np.concatenate(
        [np.arange(width, dtype=float) / 48 for width in widths]
    )
    return paced, arrival, float(origin)


def _received(path, clock):
    """Date every sample by when the stack handed its whole chunk to the agent.

    Chunks are used in order, so one waits for any before it. An agent that only gets audio as it
    plays logs no `received`, because its hand-off is the only time there is.
    """
    log = json.loads(Path(path).read_text()) if path else {}
    if "received" not in log:
        return clock
    chunks = log["received"]
    if not isinstance(chunks, list) or bool(chunks) != bool(len(clock)):
        raise ValueError("invalid voice receipts")
    starts = [chunk.get("sample") for chunk in chunks]
    times = [chunk.get("received_ms") for chunk in chunks]
    if (any(type(start) is not int for start in starts) or starts[:1] != [0][: len(starts)]
            or any(start >= end for start, end in zip(starts, [*starts[1:], len(clock)]))
            or any(type(time) not in (int, float) or not math.isfinite(time) for time in times)):
        raise ValueError("invalid voice receipts")
    latest = np.maximum.accumulate(np.array(times, dtype=float)) - log["origin_ms"]
    received = np.repeat(latest, np.diff([*starts, len(clock)]))
    # An agent may round a chunk half a sample early onto the end of the one before it.
    if np.any(received > clock + 1 / 48):
        raise ValueError("voice audio was handed off before it was received")
    return np.minimum(received, clock)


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
    pilot = audio.pilot(len(samples), corpus)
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
    return transcribe(perceptual.resample_16k(samples), cache)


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


def _meters(capture, clean, stamped, clock, latency, cache):
    # The WebRTC recorder may continue until the other direction drains.
    # Keep raw rail hits, but only listen to the projected turn, including
    # the final sub-10 ms stub that earns no alignment tick.
    region = audio.playout_region(latency, clock, tail=len(stamped) % audio.STEP)
    return perceptual.score(capture, audio.materialize_playout(clean[region], clock[region]), cache)


def score_uplink(reference, capture, corpus, *, hypothesis=None, timestamps=None, metadata=None, cache=None):
    """Score an uplink capture using pilot alignment and the offline ASR oracle."""
    stamped = np.asarray(reference, dtype=np.int16)
    if len(stamped) < audio.BLOCK:
        raise ValueError("uplink reference is shorter than one 100 ms block")
    reference = stamped[: len(stamped) // audio.STEP * audio.STEP]
    capture = np.asarray(capture, dtype=np.int16)
    clock, origin_ms = _clock(timestamps, len(capture), (metadata or {}).get("min_latency_ms", 0))
    matches, latency = _alignment(reference, capture, clock, corpus)
    active = _activity(reference, corpus)
    steps = _active_steps(active)
    clean = audio.cancel_matches(capture, stamped, matches, corpus, fit_gain=(metadata or {}).get("scenario") == "aec")
    expected, entities, _ = _entities(corpus)
    result = _hypothesis(clean, hypothesis, cache)
    text = result.get("text", "")
    silence, underruns = _interruptions(steps, capture, clock, latency) if len(capture) else (100.0, 0)
    scores = {
        **_meters(capture, clean, stamped, clock, latency, cache),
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
    # Count only active 10 ms steps, on the same grid as speech coverage.
    trailing = 0
    last = None
    for tick in reversed(np.flatnonzero(steps)):
        if latency[tick] is not None:
            last = int(tick)
            break
        trailing += 1
    scores["trailing_lost_ms"] = trailing * 10.0
    ended = last is not None and scores["trailing_lost_ms"] < TURN_LOSS_MS
    scores["end_of_turn_ms"] = latency[last] if ended else None
    # The same speech, without the time it waited for the agent to play what came before it.
    received = _received(timestamps, clock)
    position = {sample // audio.STEP: at for sample, at in matches.items()}.get(last)
    scores["speech_arrived_ms"] = float(latency[last] - (clock[position] - received[position])) if ended else None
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
        "clock": caller_clock, "heard_ms": clock, "arrival_clock": received, "origin_ms": origin_ms,
        "words": words, "token_ticks": token_ticks,
    }


def score_downlink(reference, capture, clock, temp, *, burst_origin_ms=None, barge_in_onset_ms=None, wire_series=None, scenario="tts-burst", corpus=None, clock_origin_ms=0, leak_ticks=None, cache=None):
    """Score a faster-than-real-time TTS burst with the shared audio scorer."""
    corpus = corpus or {}
    stamped = reference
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
    # The speaker carries the same pilot in AEC and ordinary replies. Fitting
    # gain here would subtract voiced speech that correlates with the pilot.
    clean = audio.cancel_matches(capture, stamped, matches, corpus)
    visqol_reference, visqol_capture = reference, capture
    if EPOCH >= 4:
        visqol_reference, visqol_capture = _unstamp(reference, corpus), clean
    result = {
        **_meters(capture, clean, stamped, clock, latency, cache),
        "latency_ms": percentiles(matched),
        "visqol_mos": audio.visqol(visqol_reference, visqol_capture, matches, temp, speech=True),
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


def empty_downlink_scores():
    """Return paired outage metrics for a Voice path that never recovered after NAT rotation."""
    return {
        "latency_ms": None,
        "visqol_mos": None,
        "speech_coverage_pct": 0.0,
        "audio_coverage_pct": 0.0,
        "silence_pct": 100.0,
        "underruns": 0,
        "ttfa_ms": None,
        "clicks": 0,
        "buzz_ms": 0.0,
        "true_peak_dbtp": None,
        "clipped_samples": 0,
        "loudness_lufs": None,
        "dnsmos_sig": None,
        "dnsmos_bak": None,
        "dnsmos_ovr": None,
        "post_interrupt_wire_bytes": None,
        "barge_in_stop_ms": None,
        "barge_in_post_stop_leak_ms": None,
        "post_interrupt_tail_wire_bytes": None,
    }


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


def _tick(index, latency, matched):
    """Return the timeline fields that both turns share."""
    return {"schema_version": SCHEMA_VERSION, "suite": SUITE, "epoch": EPOCH,
            "sample_10ms": index, "latency_ms": latency, "matched": matched}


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


def grade(reference_dir, capture_dir, output, *, cache=None, parallel=True):
    """Atomically grade a stamped corpus asset and captured audio directory."""
    reference_dir, capture_dir, output = map(Path, (reference_dir, capture_dir, output))
    output.parent.mkdir(parents=True, exist_ok=True)
    corpus = json.loads((reference_dir / "corpus.json").read_text())
    if corpus.get("manifest_sha256") != VOICE_MANIFEST[1]:
        raise ValueError("voice fixture was not stamped from the pinned corpus manifest, so stamp it again")
    expected_pilot = registry.policy().get("pilot_chip_samples", 8)
    if corpus.get("pilot_chip_samples", 8) != expected_pilot:
        raise ValueError("voice fixture uses a different pilot chip length than the selected epoch")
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
    adapter_manifest = json.loads((capture_dir / "adapter.json").read_text()) if (capture_dir / "adapter.json").exists() else {}
    min_latency_ms = adapter_manifest.get("min_latency_ms") or 0
    wire = capture_dir / "wire_bytes_series.jsonl"
    with tempfile.TemporaryDirectory(dir=output.parent) as directory:
        temp = Path(directory)
        result_dir = temp / "result"
        result_dir.mkdir()
        up = partial(
            score_uplink,
            reference,
            capture,
            uplink_corpus,
            timestamps=capture_dir / "timestamps.json" if (capture_dir / "timestamps.json").exists() else None,
            metadata={**metadata, "min_latency_ms": min_latency_ms},
            cache=cache,
        )
        scenario = metadata.get("scenario", "clean")
        down = None
        downlink_path = capture_dir / "downlink.wav"
        nonrecovered_rebind = metadata.get("scenario_kind", scenario) == "nat-rebind" and metadata.get("rebind_outage", False)
        if scenario in ("aec", "barge-in") and not downlink_path.exists():
            raise ValueError(f"{scenario} capture requires downlink.wav")
        if downlink_path.exists() and not (nonrecovered_rebind and downlink_path.stat().st_size <= 44):
            asset = _select_asset(corpus, metadata, "downlink_reply", "downlink_asset_id")
            down_corpus = {**corpus, **asset}
            down_ref = audio.read_wav(reference_dir / asset.get("path", asset.get("stamped_path", "")))
            down_path = capture_dir / "downlink_timestamps.json"
            if not down_path.exists():
                raise ValueError("downlink capture requires downlink_timestamps.json")
            speaker = audio.read_wav(downlink_path)
            down_clock, down_origin = _clock(down_path, len(speaker))
            leaks = set()
            down = partial(
                score_downlink,
                down_ref, speaker, down_clock, temp, clock_origin_ms=down_origin,
                burst_origin_ms=metadata.get("burst_origin_ms"),
                wire_series=wire if wire.exists() else None, scenario=scenario, corpus=down_corpus,
                barge_in_onset_ms=metadata.get("barge_in_onset_ms"), leak_ticks=leaks, cache=cache,
            )
        elif nonrecovered_rebind:
            asset = _select_asset(corpus, metadata, "downlink_reply", "downlink_asset_id")
            down_ref = audio.read_wav(reference_dir / asset.get("path", asset.get("stamped_path", "")))
            # Keep the pinned reply timeline and a silent reference-length right channel so
            # bundle fingerprints and publication retain comparable reply duration.
            down = lambda: (empty_downlink_scores(), [None] * ((len(down_ref) + audio.STEP - 1) // audio.STEP))
            speaker = np.zeros_like(down_ref)
            down_clock = np.arange(len(down_ref), dtype=np.float64) / 48
            down_origin = float(metadata.get("rebind_ms", 0))
        if down and parallel:
            with ThreadPoolExecutor(1) as pool:
                future = pool.submit(up)
                downlink, down_latency = down()
                uplink, details = future.result()
        else:
            uplink, details = up()
            if down:
                downlink, down_latency = down()
        provenance = dict(text_normalizer_version=TEXT_NORMALIZER_VERSION, asr_model_sha256=ASR_MODEL_SHA256, corpus_manifest_sha256=corpus["manifest_sha256"])
        report = dict(schema_version=SCHEMA_VERSION, suite=SUITE, epoch=EPOCH,
                      scenario=scenario, uplink=uplink,
                      entities=uplink_asset.get("entities", []), dnsmos_model_sha256=perceptual.DNSMOS_MODEL[1], **provenance)
        if down:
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
                clean = audio.cancel_matches(speaker, down_ref, matches, down_corpus, fit_gain=True)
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
                aec.update(perceptual.score_aecmos(render[lead:], near + echo, mic, cache))
                report["aecmos_model_sha256"] = perceptual.AECMOS_MODEL[1]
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
        _write_clip(reference, heard, heard_ms, result_dir / "conversation.wav")
        if output.exists():
            raise ValueError("output already exists")
        result_dir.rename(output)


def manifests(directory, captures, workers):
    """Split triples evenly across workers, keeping each capture on one worker."""
    for index in range(min(workers, len(captures))):
        path = directory / f"worker-{index}.json"
        path.write_text(json.dumps([list(map(str, job)) for job in captures[index::workers]]))
        yield path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("paths", type=Path, nargs="*", metavar="PATH", help="reference capture output")
    parser.add_argument("--batch", type=Path, help="JSON array of [reference, capture, output] triples")
    parser.add_argument("--cache", type=Path)
    args = parser.parse_intermixed_args()
    if args.batch is None:
        if len(args.paths) != 3:
            parser.error("expected reference, capture and output")
        grade(*args.paths, cache=args.cache)
        return
    if args.paths:
        parser.error("--batch cannot be combined with capture paths")
    jobs = json.loads(args.batch.read_text())
    if not isinstance(jobs, list) or not jobs or not all(
        isinstance(job, list) and len(job) == 3 and all(isinstance(path, str) and path for path in job)
        for job in jobs
    ):
        parser.error("expected a nonempty array of [reference, capture, output] paths")
    for job in jobs:
        grade(*job, cache=args.cache, parallel=False)


if __name__ == "__main__":
    main()
