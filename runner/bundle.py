"""Summaries are computed only over complete, validated three-seed cells."""

import hashlib
import json
import math
import re
from collections import Counter
from contextlib import contextmanager
from pathlib import Path
from statistics import median, quantiles
from tempfile import TemporaryDirectory

from grader import perceptual
from grader.report import EPOCH, SCHEMA_VERSION, STARTUP, serialize
from .matrix import POLICY, SEEDS, Cell, matrix

TRANSPORT = ("profile.toml", "adapter.json", "impairment.report.json", "presentation.json", "host.jsonl", "wire_series.jsonl")
EVIDENCE = (*TRANSPORT, "report.json", "timeline.jsonl", "comparison.mp4")
# The rows of either suite when no media arrived.
MAY_BE_EMPTY = ("timeline.jsonl", "voice-timeline.jsonl")

METRICS = {
    "startup": STARTUP,
    "video": ("frames_received_pct", "freeze_pct", "max_freeze_ms", "effective_fps",
              "latency_ms.p50", "latency_ms.p95", "latency_ms.p99", "recovery.time_to_720p_ms",
              "recovery.time_to_latency_ms", "vmaf.mean", "vmaf.p05"),
    "audio": ("audio_coverage_pct", "silence_pct", "underruns", "latency_ms.p50",
              "latency_ms.p95", "latency_ms.p99", "visqol_mos", *perceptual.METRICS),
    "av_sync": ("lip_sync_ms.p50", "lip_sync_ms.p95", "lip_sync_ms.p99", "within_10ms_pct", "within_45ms_pct"),
}


def metrics(report, dynamic=False):
    """Extract current-epoch scores, preserving unavailable measurements."""
    for field in ("schema_version", "epoch"):
        if type(report.get(field)) is not int or report[field] != (SCHEMA_VERSION if field == "schema_version" else EPOCH):
            raise ValueError(f"incompatible {field}")
    serialize(report.get("startup"), report["video"], report["audio"], report["av_sync"],
              dnsmos_model_sha256=report.get("dnsmos_model_sha256"))
    if report["startup"]["warmup_s"] != POLICY["warmup_s"]:
        raise ValueError("incompatible warmup_s")
    if ("recovery" in report["video"]) != dynamic:
        raise ValueError("recovery metrics required only on dynamic profiles")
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
    if values["av_sync.lip_sync_ms.p50"] is None:
        raise ValueError("Clean requires av_sync.lip_sync_ms")


def summarize(values):
    """Never discard a missing seed to improve a conditional score."""
    if None in values:
        return None
    low, _, high = quantiles(values, n=4, method="inclusive")
    return dict(median=median(values), iqr=high - low, min=min(values), max=max(values))


def fingerprint(path: Path, required=EVIDENCE) -> dict[str, str]:
    """Bind successful verification to the exact raw evidence that will ship."""
    result = {}
    for name in required:
        file = path / name
        if file.is_symlink() or not file.is_file() or (not file.stat().st_size and name not in MAY_BE_EMPTY):
            raise ValueError(f"missing evidence: {file}")
        with file.open("rb") as stream:
            result[name] = hashlib.file_digest(stream, "sha256").hexdigest()
    return result


def reports(root: Path, completed: dict, cells, seeds, fingerprint):
    """Yield each cell's reports, for a suite's exact matrix with unchanged evidence."""
    cells = list(cells)
    if completed.keys() != {(cell, seed) for cell in cells for seed in seeds}:
        raise ValueError("incomplete or unexpected matrix")
    for cell in cells:
        found = []
        for seed in seeds:
            path = root / cell.path / str(seed)
            if fingerprint(path) != completed[cell, seed]:
                raise ValueError(f"changed evidence: {path}")
            found.append(json.loads((path / "report.json").read_text()))
        yield cell, found


@contextmanager
def staged(output: Path):
    """Yield an empty folder. Its `bundle` becomes the output, whole, once the block succeeds."""
    if output.exists():
        raise FileExistsError(output)
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=output.parent) as folder:
        yield Path(folder)
        Path(folder, "bundle").rename(output)


def index(root: Path, completed: dict[tuple[Cell, int], dict]):
    """Only the runner adds a receipt after successful capture, verification and grading."""
    cells = {}
    for cell, found in reports(root, completed, matrix(), SEEDS, fingerprint):
        runs = [metrics(report, cell.dynamic) for report in found]
        cells[str(cell.path)] = {key: summarize([run[key] for run in runs]) for key in runs[0]}
    return dict(epoch=EPOCH, schema_version=SCHEMA_VERSION, seeds=SEEDS, policy=POLICY, cells=cells)
