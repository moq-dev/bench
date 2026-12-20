"""Voice epoch publication and Clean gate enforcement."""

from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path

from grader.voice.report import EPOCH, SCHEMA_VERSION, validate
from .matrix import VOICE_SEEDS, VoiceCell, voice_matrix

REQUIRED = ("profile.toml", "adapter.json", "impairment.report.json", "wire_bytes_series.jsonl", "host.jsonl",
            "report.json", "transcript.json", "voice-timeline.jsonl", "conversation.wav", "comparison.mp4")


def clean(report: dict) -> None:
    """Apply Voice Clean sanity floors before allowing impaired cells."""
    validate(report)
    sections = [report.get("uplink"), report.get("downlink")]
    section = next((value for value in sections if isinstance(value, dict)), None)
    if section is None:
        raise ValueError("Voice Clean report has no media section")
    floors = (("speech_coverage_pct", 98), ("audio_coverage_pct", 98), ("visqol_mos", 2.8))
    for key, floor in floors:
        value = section.get(key)
        if value is None or value < floor:
            raise ValueError(f"Voice Clean requires {key} >= {floor}")
    if section.get("silence_pct", 100) > 2:
        raise ValueError("Voice Clean has excessive silence")
    if section.get("wer", 1) > 0.2:
        raise ValueError("Voice Clean WER floor failed")
    if section.get("entity_accuracy_pct", 0) < 98:
        raise ValueError("Voice Clean entity accuracy floor failed")
    if isinstance(report.get("aec"), dict) and report["aec"].get("entity_accuracy_pct", 0) < 98:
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
        for seed in VOICE_SEEDS:
            path = root / cell.path / str(seed)
            if fingerprint(path) != completed[cell, seed]:
                raise ValueError(f"changed Voice evidence: {path}")
            report = json.loads((path / "report.json").read_text())
            if cell.profile == "clean":
                clean(report)
        cells[str(cell.path)] = {"seeds": list(VOICE_SEEDS)}
    return {"suite": "voice", "epoch": EPOCH, "schema_version": SCHEMA_VERSION,
            "seeds": list(VOICE_SEEDS), "cells": cells}
