"""Voice epoch publication and Clean gate enforcement."""

from __future__ import annotations

import json
import math
from dataclasses import dataclass
from functools import partial
from pathlib import Path

from grader.voice.normalize import TEXT_NORMALIZER_VERSION, normalize, word_errors
from grader.voice.report import EPOCH, EVIDENCE, SCHEMA_VERSION, SUITE, validate
from .. import bundle as evidence
from .contract import VoiceManifest, rebound_ms, verify_adapter, verify_handoffs
from .impairment import ImpairmentReport, verify_impairment, verify_wire_series
from .matrix import (POLICY, TTS_SPEED, VOICE_DEFAULT_LATENCY_MS, VOICE_DEFAULT_MIN_LATENCY_MS, VOICE_ROWS,
                     VOICE_SEEDS, VoiceCell, latency_budget, min_latency_budget, scenario_policy, voice_matrix)
from .presentation import verify_presentation

REQUIRED = ("profile.toml", "adapter.json", "backend.json", "impairment.report.json", "presentation.json", "wire_bytes_series.jsonl", "host.jsonl",
            *EVIDENCE)
# duration_ms from the corpus manifest pinned by grader.stamp.VOICE_MANIFEST.
# Echo and barge-in extend the caller timeline beyond this scoring interval.
CALLER_TICKS = {"caller-turn-01": 6460}[POLICY["uplink_asset_id"]] // 10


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


fingerprint = partial(evidence.fingerprint, required=REQUIRED)


def verify_call(path, cell, seed, floor, latency, *, diagnostic: bool = False):
    policy = scenario_policy(cell.profile)
    direction = policy["direction"]
    backend = path / "backend.json"
    report = json.loads(backend.read_text())
    rebind = policy["kind"] == "nat-rebind"
    manifest = verify_adapter(
        path / "adapter.json", VOICE_ROWS[cell.adapter], mode=cell.mode, max_latency_ms=latency, min_latency_ms=floor,
        expected_remote=report["endpoint"], expected_interface="veth-c",
        require_rebind=rebind, rebind_at_ms=rebound_ms(report) if rebind else None,
        diagnostic=diagnostic)
    verified = verify_impairment(
        backend, direction=direction, encoded_bytes=manifest.encoded_bytes[direction],
        profile=cell.profile, seed=seed, require_rebind=rebind,
        require_live_reply=policy["kind"] == "downlink-blackout")
    return manifest, verified


def verify_timeline(path, section, *, padded=False, untimed=False):
    """Require one valid row per 10 ms tick and account for every audio match."""
    rows, matched = [], 0
    with path.open() as stream:
        for index, line in enumerate(stream):
            row = json.loads(line)
            if (not isinstance(row, dict) or row.get("suite") != SUITE
                    or type(row.get("epoch")) is not int or row["epoch"] != EPOCH
                    or type(row.get("schema_version")) is not int or row["schema_version"] != SCHEMA_VERSION
                    or type(row.get("sample_10ms")) is not int or row["sample_10ms"] != index
                    or type(row.get("matched")) is not bool or "latency_ms" not in row):
                raise ValueError(f"invalid {path.name} tick {index}")
            latency = row["latency_ms"]
            if row["matched"] and not untimed:
                if type(latency) not in (int, float) or not math.isfinite(latency):
                    raise ValueError(f"invalid {path.name} latency_ms")
            elif latency is not None:
                raise ValueError(f"unexpected {path.name} latency_ms")
            if row["matched"]:
                if padded and index >= CALLER_TICKS:
                    raise ValueError(f"unexpected {path.name} match after the caller turn")
                matched += 1
            rows.append(row)
    ticks = CALLER_TICKS if padded else len(rows)
    if not ticks or len(rows) < ticks or section["audio_coverage_pct"] != 100 * matched / ticks:
        raise ValueError(f"{path.name} disagrees with audio_coverage_pct")
    return rows


def verify_transcript(transcript, report):
    """Recompute the published word errors from the exact reference and hypothesis."""
    if (not isinstance(transcript.get("reference"), str) or not isinstance(transcript.get("hypothesis"), str)
            or not isinstance(transcript.get("entities"), list)
            or any(not isinstance(entity.get("text") if isinstance(entity, dict) else entity, str)
                   for entity in transcript["entities"])
            or type(transcript.get("text_normalizer_version")) is not int
            or transcript["text_normalizer_version"] != TEXT_NORMALIZER_VERSION
            or any(transcript.get(key) != report[key] for key in
                   ("entities", "text_normalizer_version", "asr_model_sha256", "corpus_manifest_sha256"))):
        raise ValueError("transcript.json disagrees with report.json provenance")
    words = normalize(transcript["reference"])
    errors = word_errors(words, normalize(transcript["hypothesis"]))
    if (not words or transcript["hypothesis"] != report["uplink"]["hypothesis"]
            or abs(len(errors) / len(words) - report["uplink"]["wer"]) > 1e-9):
        raise ValueError("report.json's word error rate does not match transcript.json")
    return errors


@dataclass(frozen=True)
class VerifiedSeed:
    hashes: dict[str, str]
    manifest: VoiceManifest
    impairment: ImpairmentReport
    presentation: dict
    report: dict
    transcript: dict
    errors: list[dict]
    rows: list[dict]
    reply_ticks: int


def verify_seed(path: Path, cell: VoiceCell, seed: int, *, min_latency_ms=None, max_latency_ms=None,
                diagnostic=False, preview=False) -> VerifiedSeed:
    """Check one complete Voice seed from the evidence that will ship."""
    hashes = evidence.verify_files(path, REQUIRED, cell.profile_text(seed), allow_receipt=diagnostic or preview)
    policy = scenario_policy(cell.profile)
    kind = policy["kind"]
    floor = min_latency_budget(policy, VOICE_DEFAULT_MIN_LATENCY_MS if min_latency_ms is None else min_latency_ms)
    latency = latency_budget(policy, VOICE_DEFAULT_LATENCY_MS if max_latency_ms is None else max_latency_ms)
    if floor > latency:
        raise ValueError(f"min_latency_ms ({floor}) must not exceed max_latency_ms ({latency})")
    manifest, verdict = verify_call(path, cell, seed, floor, latency, diagnostic=diagnostic)
    if verdict.as_dict() != json.loads((path / "impairment.report.json").read_text()):
        raise ValueError("impairment.report.json does not support its verdict")
    window = verify_wire_series(path / "wire_bytes_series.jsonl", verdict.raw)
    report = json.loads((path / "report.json").read_text())
    validate(report)
    if (type(report["epoch"]) is not int or type(report["schema_version"]) is not int
            or (report["epoch"], report["schema_version"], report.get("scenario")) != (EPOCH, SCHEMA_VERSION, cell.profile)):
        raise ValueError("mismatched Voice epoch, schema or scenario")
    if cell.profile == "clean":
        clean(report)
    rows = verify_timeline(path / "voice-timeline.jsonl", report["uplink"], padded=kind in ("aec", "barge-in"))
    reply = verify_timeline(path / "reply-timeline.jsonl", report["downlink"], untimed=kind == "aec")
    verify_handoffs(manifest.raw["agent"].get("tts_handoff_ms"), transport=manifest.transport,
                    reply_ms=10 * len(reply), speed=TTS_SPEED, window=window)
    shown = json.loads((path / "presentation.json").read_text())
    verify_presentation(VOICE_ROWS[cell.adapter], kind, manifest.raw, shown, window)
    transcript = json.loads((path / "transcript.json").read_text())
    errors = verify_transcript(transcript, report)
    return VerifiedSeed(hashes, manifest, verdict, shown, report, transcript, errors, rows, len(reply))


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
            if cell.profile == "clean":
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
