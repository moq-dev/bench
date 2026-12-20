"""Summaries are computed only over complete, validated three-seed cells."""

import hashlib
import json
import math
import re
from pathlib import Path
from statistics import median, quantiles

from grader.report import serialize
from .matrix import POLICY, SEEDS, Cell, matrix

TRANSPORT = ("profile.toml", "adapter.json", "shaper.report.json", "host.jsonl")

METRICS = {
    "video": ("frames_received_pct", "freeze_pct", "max_freeze_ms", "effective_fps",
              "ttff_ms", "latency_ms.p50", "latency_ms.p95", "vmaf.mean", "vmaf.p05"),
    "audio": ("audio_coverage_pct", "silence_pct", "underruns", "latency_ms.p50",
              "latency_ms.p95", "visqol_mos"),
    "av_sync": ("lip_sync_ms.p50", "lip_sync_ms.p95", "within_10ms_pct", "within_45ms_pct"),
}


def metrics(report):
    """Extract schema-v1 scores, preserving unavailable measurements."""
    for field in ("schema_version", "epoch"):
        if type(report.get(field)) is not int or report[field] != 1:
            raise ValueError(f"incompatible {field}")
    serialize(report["video"], report["audio"], report["av_sync"])
    result = {}
    for section, paths in METRICS.items():
        for path in paths:
            value = report[section]
            for field in path.split("."):
                if value is not None:
                    value = value[field]
            if value is not None and (type(value) not in (float, int) or not math.isfinite(value)):
                raise ValueError(f"invalid {path}")
            result[f"{section}.{path}"] = value
    return result


def native_resolution(report, sizes):
    """Require complete native layer counts alongside the fixed Y4M canvas."""
    histogram = report["video"]["resolution_histogram"]
    if not isinstance(sizes, dict) or any(
        not re.fullmatch(r"[1-9][0-9]*x[1-9][0-9]*", size) or type(count) is not int or count <= 0
        for size, count in sizes.items()
    ):
        raise ValueError("invalid decoded_sizes")
    if sum(sizes.values()) != sum(histogram.values()):
        raise ValueError("decoded_sizes does not cover the capture")
    if sizes:
        width, height = max(
            (tuple(map(int, size.split("x"))) for size in sizes),
            key=lambda dimensions: dimensions[0] * dimensions[1],
        )
        if width < 192 or height < 120:
            width, height = max(width, 320), max(height, 180)
        width += width % 2
        height += height % 2
    else:
        width, height = 1280, 720
    if histogram != {f"{width}x{height}": sum(histogram.values())}:
        raise ValueError("decoded_sizes does not match the Y4M canvas")


def clean(report, values):
    """Gate each baseline seed before starting any impaired run."""
    histogram = report["video"]["resolution_histogram"]
    if set(histogram) != {"1280x720"} or histogram["1280x720"] <= 0:
        raise ValueError("Clean requires 720p")
    for key, floor in POLICY["clean"].items():
        if values[key] is None or values[key] < floor:
            raise ValueError(f"Clean requires {key} >= {floor}")
    if values["audio.silence_pct"] > POLICY["max_silence_pct"]:
        raise ValueError("excessive Clean silence")
    offset = values["av_sync.lip_sync_ms.p50"]
    if offset is None or abs(offset) > 30:
        raise ValueError("Clean lip sync outside ±30 ms")


def summarize(values):
    """Never discard a missing seed to improve a conditional score."""
    if None in values:
        return None
    low, _, high = quantiles(values, n=4, method="inclusive")
    return dict(median=median(values), iqr=high - low, min=min(values), max=max(values))


def fingerprint(path: Path) -> dict[str, str]:
    """Bind successful verification to the exact raw evidence that will ship."""
    result = {}
    for name in (*TRANSPORT, "report.json", "timeline.jsonl", "comparison.mp4"):
        file = path / name
        if file.is_symlink() or not file.is_file() or (not file.stat().st_size and name != "timeline.jsonl"):
            raise ValueError(f"missing evidence: {file}")
        with file.open("rb") as stream:
            result[name] = hashlib.file_digest(stream, "sha256").hexdigest()
    return result


def index(root: Path, completed: dict[tuple[Cell, int], dict]):
    """Only the runner adds a receipt after successful capture, verification and grading."""
    expected = {(cell, seed) for cell in matrix() for seed in SEEDS}
    if completed.keys() != expected:
        raise ValueError("incomplete or unexpected matrix")
    cells = {}
    for cell in matrix():
        runs = []
        for seed in SEEDS:
            path = root / cell.path / str(seed)
            if fingerprint(path) != completed[cell, seed]:
                raise ValueError(f"changed evidence: {path}")
            report = json.loads((path / "report.json").read_text())
            runs.append(metrics(report))
        cells[str(cell.path)] = {key: summarize([run[key] for run in runs]) for key in runs[0]}
    return dict(epoch=1, schema_version=1, seeds=SEEDS, policy=POLICY, cells=cells)
