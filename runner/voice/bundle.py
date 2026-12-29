"""Voice epoch publication and Clean gate enforcement."""

from __future__ import annotations

import math
from functools import partial
from pathlib import Path

from grader.voice.report import EPOCH, EVIDENCE, SCHEMA_VERSION, validate
from .. import common as evidence
from .matrix import POLICY, VOICE_SEEDS, VoiceCell, gated, voice_matrix

REQUIRED = ("profile.toml", "adapter.json", "backend.json", "impairment.report.json", "presentation.json", "wire_bytes_series.jsonl", "host.jsonl",
            *EVIDENCE)


def clean(report: dict) -> None:
    """Apply Voice Clean sanity floors before allowing impaired cells."""
    validate(report)
    uplink, downlink = report.get("uplink"), report.get("downlink")
    if not isinstance(uplink, dict) or not isinstance(downlink, dict):
        raise ValueError("Voice Clean requires uplink and downlink sections")
    if not gated(report.get("scenario")):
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


fingerprint = partial(evidence.fingerprint, required=REQUIRED)


def index(root: Path, completed: dict[tuple[VoiceCell, int], dict[str, str]], contention_reruns=()) -> dict:
    """Publish only an exact, complete epoch matrix with unchanged evidence."""
    if POLICY["epoch"] != EPOCH or POLICY["schema_version"] != SCHEMA_VERSION:
        raise ValueError("Voice profile policy and grader schema are from different epochs")
    cells = {}
    for cell, reports in evidence.reports(root, completed, voice_matrix(), VOICE_SEEDS, fingerprint):
        for report in reports:
            validate(report)
            if (report["epoch"], report["schema_version"], report.get("scenario")) != (EPOCH, SCHEMA_VERSION, cell.profile):
                raise ValueError("mismatched Voice epoch, schema or scenario")
            if gated(cell.profile):
                clean(report)
        metrics = {}
        for section in ("uplink", "downlink", "aec"):
            values = [report.get(section, {}) for report in reports]
            keys = set().union(*(value.keys() for value in values))
            for key in sorted(keys):
                numbers = [value.get(key) for value in values]
                present = [number for number in numbers if number is not None]
                if present and all(type(number) in (int, float) and math.isfinite(number) for number in present):
                    metrics[f"{section}.{key}"] = evidence.summarize(numbers)
        cells[str(cell.path)] = metrics
    return {"suite": "voice", "epoch": EPOCH, "schema_version": SCHEMA_VERSION,
            "seeds": list(VOICE_SEEDS), "contention_reruns": list(contention_reruns), "cells": cells}
