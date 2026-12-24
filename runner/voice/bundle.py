"""Voice epoch publication and Clean gate enforcement."""

from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path

from grader.voice.report import EPOCH, SCHEMA_VERSION, validate
from .matrix import VOICE_SEEDS, VoiceCell, voice_matrix
from .matrix import POLICY
from runner.bundle import ATTEMPTS, attempts, summarize

REQUIRED = ("profile.toml", "adapter.json", "backend.json", "impairment.report.json", "wire_bytes_series.jsonl", "host.jsonl", ATTEMPTS,
            "report.json", "transcript.json", "voice-timeline.jsonl", "conversation.wav", "comparison.mp4")


def clean(report: dict) -> None:
    """Apply Voice Clean sanity floors before allowing impaired cells."""
    validate(report)
    uplink, downlink = report.get("uplink"), report.get("downlink")
    if not isinstance(uplink, dict) or not isinstance(downlink, dict):
        raise ValueError("Voice Clean requires uplink and downlink sections")
    if report.get("scenario") != "clean":
        raise ValueError("Clean requires a clean capture")
    for section in (uplink, downlink):
        if section["speech_coverage_pct"] < POLICY["min_speech_coverage_pct"]:
            raise ValueError("insufficient Voice speech coverage")
        if section["silence_pct"] > POLICY["max_silence_pct"]:
            raise ValueError("excessive Voice silence")
    for section, key, low, high in (
        (uplink, "wer", 0, POLICY["max_wer"]),
        (uplink, "entity_accuracy_pct", POLICY["min_entity_accuracy_pct"], 100),
        (downlink, "visqol_mos", POLICY["min_visqol_mos"], 5),
    ):
        value = section.get(key)
        if type(value) not in (int, float) or not low <= value <= high:
            raise ValueError(f"Voice Clean failed {key}")
    if isinstance(report.get("aec"), dict) and report["aec"].get("entity_accuracy_pct", 0) < POLICY["min_entity_accuracy_pct"]:
        raise ValueError("Voice Clean AEC entity accuracy floor failed")


def fingerprint(path: Path) -> dict[str, str]:
    """Hash every evidence artifact that is published for a cell."""
    result = {}
    for name in REQUIRED:
        item = path / name
        if item.is_symlink() or not item.is_file() or (not item.stat().st_size and name != "voice-timeline.jsonl"):
            raise ValueError(f"missing Voice evidence: {item}")
        with item.open("rb") as stream:
            result[name] = hashlib.file_digest(stream, "sha256").hexdigest()
    return result


def index(root: Path, completed: dict[tuple[VoiceCell, int], dict[str, str]]) -> dict:
    """Publish only an exact, complete epoch matrix with unchanged evidence."""
    if POLICY["epoch"] != EPOCH or POLICY["schema_version"] != SCHEMA_VERSION:
        raise ValueError("Voice profile policy and grader schema are from different epochs")
    expected = {(cell, seed) for cell in voice_matrix() for seed in VOICE_SEEDS}
    if completed.keys() != expected:
        raise ValueError("incomplete or unexpected Voice matrix")
    cells, recordings = {}, {}
    for cell in voice_matrix():
        reports = []
        for seed in VOICE_SEEDS:
            path = root / cell.path / str(seed)
            if fingerprint(path) != completed[cell, seed]:
                raise ValueError(f"changed Voice evidence: {path}")
            report = json.loads((path / "report.json").read_text())
            validate(report)
            if report["schema_version"] != SCHEMA_VERSION or report.get("scenario") != cell.profile:
                raise ValueError("mismatched Voice schema or scenario")
            if cell.profile == "clean":
                clean(report)
            reports.append(report)
        metrics = {}
        for section in ("uplink", "downlink", "aec"):
            values = [report.get(section, {}) for report in reports]
            keys = set().union(*(value.keys() for value in values))
            for key in keys:
                numbers = [value.get(key) for value in values]
                present = [number for number in numbers if number is not None]
                if present and all(type(number) in (int, float) and math.isfinite(number) for number in present):
                    metrics[f"{section}.{key}"] = summarize(numbers)
        cells[str(cell.path)] = metrics
        recordings[str(cell.path)] = [attempts(root / cell.path / str(seed)) for seed in VOICE_SEEDS]
    return {"suite": "voice", "epoch": EPOCH, "schema_version": SCHEMA_VERSION,
            "seeds": list(VOICE_SEEDS), "attempts": recordings, "cells": cells}
