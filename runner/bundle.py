"""Summaries are computed only over complete, validated three-seed cells."""

import json
import math
import re
from collections import Counter
from pathlib import Path

from grader import perceptual
from grader.report import EPOCH, SCHEMA_VERSION, STARTUP, serialize
from .common import Diagnostic, POLICY, SEEDS, diagnostic_flags, diagnostic_source_identity, fingerprint, regular, reports, selected_seeds, selectors, staged, summarize
from .matrix import Cell, matrix

TRANSPORT = ("profile.toml", "adapter.json", "impairment.report.json", "presentation.json", "host.jsonl", "wire_series.jsonl")
EVIDENCE = (*TRANSPORT, "report.json", "timeline.jsonl", "comparison.mp4")
# The rows of either suite when no media arrived.
MAY_BE_EMPTY = ("timeline.jsonl", "voice-timeline.jsonl")

METRICS = {
    "startup": STARTUP,
    "video": ("frames_received_pct", "freeze_pct", "max_freeze_ms", "cadence_jitter_ms", "unreadable_frames", "effective_fps",
              "latency_ms.p50", "latency_ms.p95", "latency_ms.p99", "recovery.time_to_720p_ms",
              "recovery.time_to_latency_ms", "vmaf.mean", "vmaf.p05"),
    "audio": ("audio_coverage_pct", "silence_pct", "underruns", "latency_ms.p50",
              "latency_ms.p95", "latency_ms.p99", "visqol_mos", *perceptual.METRICS),
    "av_sync": ("lip_sync_ms.p05", "lip_sync_ms.p50", "lip_sync_ms.p95", "lip_sync_ms.p99", "lip_sync_ms.abs_p95",
                "within_10ms_pct", "within_45ms_pct"),
}


def metrics(report, dynamic=False):
    """Extract current-epoch scores, preserving unavailable measurements."""
    for field in ("schema_version", "epoch"):
        if type(report.get(field)) is not int or report[field] != (SCHEMA_VERSION if field == "schema_version" else EPOCH):
            raise ValueError(f"incompatible {field}")
    serialize(report.get("startup"), report["video"], report["audio"], report["av_sync"],
              dnsmos_model_sha256=report.get("dnsmos_model_sha256"))
    if report["startup"].get("warmup_s") != POLICY["warmup_s"]:
        raise ValueError("incompatible warmup_s")
    result = {}
    for section, paths in METRICS.items():
        for path in paths:
            if path.startswith("recovery.") and not dynamic:
                continue
            value = report[section]
            for field in path.split("."):
                if value is not None:
                    value = value[field]
            if value is not None and (type(value) not in (float, int) or not math.isfinite(value)):
                raise ValueError(f"invalid {path}")
            result[f"{section}.{path}"] = value
    if ("recovery" in report["video"]) != dynamic:
        raise ValueError("recovery metrics required only on dynamic profiles")
    return result


def native_resolution(timestamps, sizes):
    """Match the adapter's layer counts to every presented frame, including warmup."""
    if not isinstance(sizes, dict) or any(
        not re.fullmatch(r"[1-9][0-9]*x[1-9][0-9]*", size) or type(count) is not int or count <= 0
        for size, count in sizes.items()
    ):
        raise ValueError("invalid decoded_sizes")
    if sizes != Counter(f"{frame['width']}x{frame['height']}" for frame in timestamps["video"]):
        raise ValueError("decoded_sizes does not match timestamps.json")


def clean(report, values):
    """Gate each baseline seed on objective capture integrity before impaired runs."""
    histogram = report["video"]["resolution_histogram"]
    if set(histogram) != {"1280x720"} or histogram["1280x720"] <= 0:
        raise ValueError(f"Clean requires native 720p in every scored frame (got {histogram!r})")
    for key in STARTUP:
        if values[f"startup.{key}"] is None:
            raise ValueError(f"Clean requires {key}")
    if values["startup.time_to_720p_ms"] > POLICY["warmup_s"] * 1000:
        raise ValueError(f"Clean requires 720p within the warmup (got {values['startup.time_to_720p_ms']!r} ms)")
    for key, floor in POLICY["clean"].items():
        if values[key] is None or values[key] < floor:
            raise ValueError(f"Clean requires {key} >= {floor} (got {values[key]!r})")
    if values["audio.silence_pct"] > POLICY["max_silence_pct"]:
        raise ValueError(f"excessive Clean silence (got {values['audio.silence_pct']!r} > {POLICY['max_silence_pct']})")
    if values["av_sync.lip_sync_ms.p50"] is None:
        raise ValueError("Clean requires av_sync.lip_sync_ms")







def index(root: Path, completed: dict[tuple[Cell, int], dict], contention_reruns=()):
    """Only the runner adds a receipt after successful capture, verification and grading."""
    cells = {}
    for cell, found in reports(root, completed, matrix(), SEEDS, fingerprint):
        runs = [metrics(report, cell.dynamic) for report in found]
        cells[str(cell.path)] = {key: summarize([run[key] for run in runs]) for key in runs[0]}
    return dict(epoch=EPOCH, schema_version=SCHEMA_VERSION, seeds=SEEDS, policy=POLICY,
                contention_reruns=list(contention_reruns), cells=cells)
