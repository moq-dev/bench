"""Voice epoch publication and Clean gate enforcement."""

from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path

from grader.voice.report import EPOCH, SCHEMA_VERSION, validate
from .matrix import VOICE_SEEDS, VoiceCell, voice_matrix
from .matrix import POLICY
from runner.bundle import summarize

REQUIRED = ("profile.toml", "adapter.json", "impairment.report.json", "wire_bytes_series.jsonl", "host.jsonl",
            "report.json", "transcript.json", "voice-timeline.jsonl", "conversation.wav", "comparison.mp4")


def clean(report: dict) -> None:
    """Apply Voice Clean sanity floors before allowing impaired cells."""
    validate(report)
    uplink, downlink = report.get("uplink"), report.get("downlink")
    if not isinstance(uplink, dict) or not isinstance(downlink, dict):
        raise ValueError("Voice Clean requires uplink and downlink sections")
    for key, floor in (("speech_coverage_pct", POLICY["min_speech_coverage_pct"]),
                       ("audio_coverage_pct", POLICY["min_audio_coverage_pct"]),
                       ("wer", POLICY["max_wer"]),
                       ("entity_accuracy_pct", POLICY["min_entity_accuracy_pct"])):
        value = uplink.get(key)
        failed = value is None or (value > floor if key == "wer" else value < floor)
        if failed:
            comparator = "<=" if key == "wer" else ">="
            raise ValueError(f"Voice Clean requires {key} {comparator} {floor}")
    if uplink.get("silence_pct", 100) > POLICY["max_silence_pct"] or downlink.get("silence_pct", 100) > POLICY["max_silence_pct"]:
        raise ValueError("Voice Clean has excessive silence")
    if downlink.get("visqol_mos") is None or downlink["visqol_mos"] < POLICY["min_visqol_mos"]:
        raise ValueError("Voice Clean requires downlink visqol_mos >= configured floor")
    if isinstance(report.get("aec"), dict) and report["aec"].get("entity_accuracy_pct", 0) < POLICY["min_entity_accuracy_pct"]:
        raise ValueError("Voice Clean AEC entity accuracy floor failed")


def fingerprint(path: Path) -> dict[str, str]:
    """Hash every evidence artifact that is published for a cell."""
    result = {}
    for name in REQUIRED:
        item = path / name
        if item.is_symlink() or not item.is_file() or (not item.stat().st_size and name != "voice-timeline.jsonl"):
            raise ValueError(f"missing Voice evidence: {item}")
        result[name] = hashlib.file_digest(item.open("rb"), "sha256").hexdigest()
    return result


def index(root: Path, completed: dict[tuple[VoiceCell, int], dict[str, str]]) -> dict:
    """Publish only an exact, complete epoch matrix with unchanged evidence."""
    expected = {(cell, seed) for cell in voice_matrix() for seed in VOICE_SEEDS}
    if completed.keys() != expected:
        raise ValueError("incomplete or unexpected Voice matrix")
    cells = {}
    for cell in voice_matrix():
        reports = []
        for seed in VOICE_SEEDS:
            path = root / cell.path / str(seed)
            if fingerprint(path) != completed[cell, seed]:
                raise ValueError(f"changed Voice evidence: {path}")
            report = json.loads((path / "report.json").read_text())
            if cell.profile == "clean":
                clean(report)
            reports.append(report)
        metrics = {}
        for section in ("uplink", "downlink", "aec"):
            values = [report.get(section, {}) for report in reports]
            keys = set().union(*(value.keys() for value in values))
            for key in keys:
                numbers = [value.get(key) for value in values]
                if all(type(number) in (int, float) and math.isfinite(number) for number in numbers):
                    metrics[f"{section}.{key}"] = summarize(numbers)
        cells[str(cell.path)] = metrics
    return {"suite": "voice", "epoch": EPOCH, "schema_version": SCHEMA_VERSION,
            "seeds": list(VOICE_SEEDS), "cells": cells}
