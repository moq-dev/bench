"""Voice epoch-1 black-box scorers and atomic evidence output."""

import argparse
import json
import math
import re
import shutil
import subprocess
import tempfile
import wave
from pathlib import Path

import numpy as np

from .. import audio
from .model import transcribe
from .report import serialize

RATE = 48_000
PILOT_SEED = 1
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


def _pilot(length):
    return np.random.default_rng(PILOT_SEED).choice([-400, 400], (length + 7) // 8).repeat(8)[:length]


def _resample(samples, source_rate=RATE):
    if source_rate == 16_000:
        return samples.astype(np.float32) / 32768
    if not len(samples):
        return np.empty(0, dtype=np.float32)
    count = round(len(samples) * 16_000 / source_rate)
    positions = np.arange(count, dtype=np.float64) * source_rate / 16_000
    return np.interp(positions, np.arange(len(samples)), samples).astype(np.float32) / 32768


def _read(path):
    return audio.read_wav(path)


def _clock(path, samples):
    if path is None:
        return np.arange(samples, dtype=np.float64) / 48
    data = json.loads(Path(path).read_text())
    origin = data.get("origin_ms")
    blocks = data.get("audio")
    if type(origin) not in (int, float) or not math.isfinite(origin) or not isinstance(blocks, list):
        raise ValueError("invalid voice timestamps")
    clock = np.empty(samples)
    if not samples:
        return clock
    if not blocks or blocks[0].get("sample") != 0:
        raise ValueError("voice audio timestamps must start at sample zero")
    for index, block in enumerate(blocks):
        start = block.get("sample")
        end = blocks[index + 1].get("sample") if index + 1 < len(blocks) else samples
        capture = block.get("capture_ms")
        if type(start) is not int or not 0 <= start < end <= samples or type(capture) not in (int, float):
            raise ValueError("invalid voice audio timestamp range")
        clock[start:end] = capture - origin + np.arange(end - start) / 48
    return clock


def _activity(reference):
    energy = np.convolve(reference.astype(float) ** 2, np.ones(RATE // 100) / (RATE // 100), mode="same")
    return energy >= 32**2


def _speech_coverage(reference, captured, clock, latency):
    active = _activity(reference)
    if not active.any():
        return 100.0
    received = 0
    for sample in range(0, len(reference), audio.STEP):
        if active[sample : sample + audio.STEP].mean() < 0.5:
            continue
        if sample // audio.STEP < len(latency) and latency[sample // audio.STEP] is not None:
            received += 1
    total = sum(active[i : i + audio.STEP].mean() >= 0.5 for i in range(0, len(reference), audio.STEP))
    return 100 * received / max(total, 1)


def _entities(corpus):
    if isinstance(corpus, dict):
        corpus = corpus.get("turns", corpus.get("utterances", [corpus]))
    if not isinstance(corpus, list):
        corpus = [corpus]
    text, entities, activity = [], [], None
    for turn in corpus:
        if not isinstance(turn, dict):
            text.append(str(turn))
            continue
        text.append(turn.get("transcript", turn.get("text", "")))
        entities.extend(turn.get("entities", turn.get("high_stakes_entities", [])))
        activity = activity or turn.get("speech_activity")
    return " ".join(text), entities, activity


def _entity_accuracy(entities, hypothesis):
    if not entities:
        return 100.0
    text = " ".join(normalize(hypothesis))
    matched = sum(" ".join(normalize(entity.get("text", entity) if isinstance(entity, dict) else entity)) in text for entity in entities)
    return 100 * matched / len(entities)


def _hypothesis(samples, supplied=None, cache=None):
    if supplied is not None:
        return supplied if isinstance(supplied, dict) else {"text": str(supplied), "tokens": [], "timestamps": []}
    return transcribe(_resample(samples), cache)


def _wire_bytes(path, interrupt_ms=None):
    if path is None or interrupt_ms is None:
        return None
    before = None
    after = []
    cumulative = False
    for line in Path(path).read_text().splitlines():
        row = json.loads(line)
        timestamp = row.get("timestamp_ms", row.get("time_ms", row.get("capture_ms")))
        if type(timestamp) not in (int, float):
            raise ValueError("invalid wire byte timestamp")
        value = row.get("bytes", row.get("cumulative_bytes"))
        cumulative = cumulative or "cumulative_bytes" in row
        if type(value) is not int or value < 0:
            raise ValueError("invalid wire byte count")
        if timestamp < interrupt_ms:
            before = value
        else:
            after.append(value)
    if not after:
        return 0
    if cumulative:
        return max(0, after[-1] - (before or 0))
    return sum(after)


def score_uplink(reference, capture, corpus, *, hypothesis=None, timestamps=None, metadata=None, cache=None, wire_series=None):
    """Score prompt integrity and IP-rebind loss from black-box PCM."""
    reference = np.asarray(reference, dtype=np.int16)
    capture = np.asarray(capture, dtype=np.int16)
    clock = _clock(timestamps, len(capture))
    matches = audio.locate(reference, capture, clock) if len(capture) else {}
    latency = [None] * math.ceil(len(reference) / audio.STEP)
    for sample, position in matches.items():
        if sample // audio.STEP < len(latency):
            latency[sample // audio.STEP] = float(clock[position] - sample / 48)
    active = _speech_coverage(reference, capture, clock, latency)
    clean = capture.copy()
    pilot = _pilot(len(reference))
    for sample, position in matches.items():
        length = min(audio.STEP, len(reference) - sample, len(capture) - position)
        clean[position : position + length] -= pilot[sample : sample + length]
    # The pilot is deliberately removed after alignment, before Parakeet sees 16 kHz audio.
    clean = np.clip(clean, -32768, 32767)
    expected, entities, _ = _entities(corpus)
    result = _hypothesis(clean, hypothesis, cache)
    text = result.get("text", "")
    scores = {
        "wer": word_error_rate(expected, text),
        "entity_accuracy_pct": _entity_accuracy(entities, text),
        "speech_coverage_pct": float(active),
        "audio_coverage_pct": 100 * sum(value is not None for value in latency) / max(len(latency), 1),
        "silence_pct": 0.0,
        "underruns": int(sum(1 for a, b in zip(latency, latency[1:]) if a is not None and b is None)),
        "post_interrupt_wire_bytes": None,
        "hypothesis": text,
    }
    scores["intelligible_turn_pct"] = 100.0 if scores["wer"] <= 0.1 and scores["entity_accuracy_pct"] == 100 else 0.0
    scores["end_of_turn_ms"] = float(clock[max(matches.values())]) if matches else None
    details = metadata or {}
    rebind = details.get("ip_rebind_ms", details.get("rebind_ms")) if isinstance(details, dict) else None
    if rebind is not None:
        before = sum(position < rebind for position in matches.values())
        expected_words = len(normalize(expected))
        window = float(details.get("rebind_window_ms", 500))
        missing = sum(1 for index in range(max(0, int(rebind / 10 - window / 20)), min(len(latency), int(rebind / 10 + window / 20) + 1)) if latency[index] is None)
        scores["rebind_words_lost"] = max(0, expected_words - before - len(normalize(text)), int(missing > 0))
        scores["rebind_wer"] = scores["wer"]
        if wire_series:
            scores["post_interrupt_wire_bytes"] = _wire_bytes(wire_series, rebind)
    return scores, {"latency_ms": latency, "matches": matches, "transcript": result}


def score_downlink(reference, capture, clock, temp, *, burst_origin_ms=0, wire_series=None, scenario="tts-burst"):
    """Score a faster-than-real-time TTS burst with the shared audio scorer."""
    result, latency = audio.measure(reference, capture, clock, temp)
    received = [index for index, value in enumerate(latency) if value is not None]
    result["ttfa_ms"] = (float(clock[received[0]] - burst_origin_ms) if received else None)
    result["speech_coverage_pct"] = float(_speech_coverage(reference, capture, clock, latency))
    result["post_interrupt_wire_bytes"] = None
    if scenario == "barge-in" and wire_series:
        result["post_interrupt_wire_bytes"] = _wire_bytes(wire_series, burst_origin_ms)
    result["schema_version"] = 1
    return result, latency


def _write_conversation(reference, capture, output):
    count = max(len(reference), len(capture))
    left = np.resize(reference, count)
    right = np.resize(capture, count)
    with wave.open(str(output), "wb") as file:
        file.setparams((2, 2, RATE, 0, "NONE", ""))
        file.writeframes(np.column_stack((left, right)).astype("<i2").tobytes())


def _render_evidence(conversation, output, transcript):
    font = Path(__import__("os").environ.get("GRADER_FONT", ""))
    draw = "drawtext=text='Voice AI epoch 1':x=40:y=40:fontsize=32:fontcolor=white"
    if font.is_file():
        draw += f":fontfile='{font}'"
    graph = (
        "[0:a]channelsplit=channel_layout=stereo[left][right];"
        "[left]showwaves=s=640x360:mode=line:r=30[leftwave];"
        "[right]showwaves=s=640x360:mode=line:r=30[rightwave];"
        "[leftwave][rightwave]hstack," + draw + "[out]"
    )
    subprocess.run(["ffmpeg", "-v", "error", "-i", str(conversation), "-filter_complex", graph, "-map", "[out]", "-map", "0:a", "-t", "5", "-shortest", "-c:v", "libx264", "-c:a", "aac", "-movflags", "+faststart", str(output)], check=True)


def grade(reference_dir, capture_dir, output, *, cache=None):
    """Atomically grade a corpus fixture and captured audio directory."""
    reference_dir, capture_dir, output = map(Path, (reference_dir, capture_dir, output))
    corpus = json.loads((reference_dir / "corpus.json").read_text())
    if isinstance(corpus, dict):
        uplink = corpus.get("uplink", corpus.get("uplink_audio", corpus.get("audio", "audio.wav")))
        ref_path = reference_dir / (uplink if isinstance(uplink, str) else "audio.wav")
    else:
        ref_path = reference_dir / "audio.wav"
    capture_path = capture_dir / "audio.wav"
    reference, capture = _read(ref_path), _read(capture_path)
    with tempfile.TemporaryDirectory(dir=output.parent) as directory:
        temp = Path(directory)
        metadata = json.loads((capture_dir / "metadata.json").read_text()) if (capture_dir / "metadata.json").exists() else {}
        wire = capture_dir / "wire_bytes_series.jsonl"
        uplink, details = score_uplink(reference, capture, corpus, timestamps=capture_dir / "timestamps.json" if (capture_dir / "timestamps.json").exists() else None, metadata=metadata, cache=cache, hypothesis=metadata.get("hypothesis"), wire_series=wire if wire.exists() else None)
        report = {"schema_version": 1, "suite": "voice", "epoch": 1, "scenario": metadata.get("scenario", "clean"), "uplink": uplink, **uplink}
        downlink_name = corpus.get("downlink", corpus.get("downlink_audio")) if isinstance(corpus, dict) else None
        downlink_path = capture_dir / "downlink.wav"
        if downlink_name and downlink_path.exists():
            down_ref = reference_dir / downlink_name if isinstance(downlink_name, str) else reference_dir / "audio.wav"
            downlink, _ = score_downlink(_read(down_ref), _read(downlink_path), _clock(capture_dir / "timestamps.json" if (capture_dir / "timestamps.json").exists() else None, len(_read(downlink_path))), temp, scenario=metadata.get("scenario", "tts-burst"))
            report["downlink"] = downlink
        (temp / "report.json").write_text(serialize(report))
        (temp / "transcript.json").write_text(json.dumps({"reference": _entities(corpus)[0], "hypothesis": uplink["hypothesis"]}, indent=2) + "\n")
        with (temp / "voice-timeline.jsonl").open("w") as file:
            for index, value in enumerate(details["latency_ms"]):
                file.write(json.dumps({"schema_version": 1, "suite": "voice", "epoch": 1, "sample_10ms": index, "latency_ms": value, "matched": value is not None}) + "\n")
        _write_conversation(reference, capture, temp / "conversation.wav")
        _render_evidence(temp / "conversation.wav", temp / "comparison.mp4", uplink["hypothesis"])
        output.parent.mkdir(parents=True, exist_ok=True)
        if output.exists():
            raise ValueError("output already exists")
        temp.rename(output)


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
