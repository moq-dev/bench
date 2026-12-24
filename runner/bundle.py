"""Summaries are computed only over complete, validated three-seed cells."""

import hashlib
import json
import math
import re
from collections import Counter
from pathlib import Path
from statistics import median, quantiles

from grader.report import EPOCH, SCHEMA_VERSION, STARTUP, serialize
from .matrix import POLICY, SEEDS, Cell, matrix

TRANSPORT = ("profile.toml", "adapter.json", "impairment.report.json", "presentation.json", "host.jsonl")
# How often the host voided this capture before it was recorded undisturbed, and why.
ATTEMPTS = "attempts.json"

METRICS = {
    "startup": STARTUP,
    "video": ("frames_received_pct", "freeze_pct", "max_freeze_ms", "effective_fps",
              "latency_ms.p50", "latency_ms.p95", "vmaf.mean", "vmaf.p05"),
    "audio": ("audio_coverage_pct", "silence_pct", "underruns", "latency_ms.p50",
              "latency_ms.p95", "visqol_mos"),
    "av_sync": ("lip_sync_ms.p50", "lip_sync_ms.p95", "within_10ms_pct", "within_45ms_pct"),
}


def metrics(report):
    """Extract current-epoch scores, preserving unavailable measurements."""
    for field in ("schema_version", "epoch"):
        if type(report.get(field)) is not int or report[field] != (SCHEMA_VERSION if field == "schema_version" else EPOCH):
            raise ValueError(f"incompatible {field}")
    serialize(report.get("startup"), report["video"], report["audio"], report["av_sync"])
    if report["startup"]["warmup_s"] != POLICY["warmup_s"]:
        raise ValueError("incompatible warmup_s")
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
    """Gate each baseline seed before starting any impaired run."""
    histogram = report["video"]["resolution_histogram"]
    if set(histogram) != {"1280x720"} or histogram["1280x720"] <= 0:
        raise ValueError("Clean requires native 720p in every scored frame")
    for key in STARTUP:
        if values[f"startup.{key}"] is None:
            raise ValueError(f"Clean requires {key}")
    if values["startup.time_to_720p_ms"] > POLICY["warmup_s"] * 1000:
        raise ValueError("Clean requires 720p within the warmup")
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
    for name in (*TRANSPORT, ATTEMPTS, "report.json", "timeline.jsonl", "comparison.mp4"):
        file = path / name
        if file.is_symlink() or not file.is_file() or (not file.stat().st_size and name != "timeline.jsonl"):
            raise ValueError(f"missing evidence: {file}")
        with file.open("rb") as stream:
            result[name] = hashlib.file_digest(stream, "sha256").hexdigest()
    return result


def attempts(path: Path):
    """Count a capture's recordings, once its record accounts for each void."""
    record = json.loads((path / ATTEMPTS).read_text())
    voids = record["voids"]
    if record["attempts"] != len(voids) + 1 or any(
        void["attempt"] != number or not void["reason"] or not void["samples"] for number, void in enumerate(voids, 1)
    ):
        raise ValueError(f"unexplained attempts: {path}")
    return record["attempts"]


def index(root: Path, completed: dict[tuple[Cell, int], dict]):
    """Only the runner adds a receipt after successful capture, verification and grading."""
    expected = {(cell, seed) for cell in matrix() for seed in SEEDS}
    if completed.keys() != expected:
        raise ValueError("incomplete or unexpected matrix")
    cells, recordings = {}, {}
    for cell in matrix():
        runs = []
        for seed in SEEDS:
            path = root / cell.path / str(seed)
            if fingerprint(path) != completed[cell, seed]:
                raise ValueError(f"changed evidence: {path}")
            report = json.loads((path / "report.json").read_text())
            runs.append(metrics(report))
        recordings[str(cell.path)] = [attempts(root / cell.path / str(seed)) for seed in SEEDS]
        cells[str(cell.path)] = {key: summarize([run[key] for run in runs]) for key in runs[0]}
    return dict(epoch=EPOCH, schema_version=SCHEMA_VERSION, seeds=SEEDS, policy=POLICY,
                attempts=recordings, cells=cells)
