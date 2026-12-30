"""Summaries are computed only over complete, validated three-seed cells."""

import json
import math
import re
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

from grader import perceptual
from grader.report import EPOCH, SCHEMA_VERSION, STARTUP, serialize
from grader.y4m import FPS, FRAME_MS
from . import presentation, transport
from .common import verify_files, Diagnostic, POLICY, SEEDS, diagnostic_flags, diagnostic_source_identity, fingerprint, regular, reports, selected_seeds, selectors, staged, summarize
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


def native_resolution(counts, sizes):
    """Match the adapter's layer counts to every presented frame, including warmup."""
    if not isinstance(sizes, dict) or any(
        not re.fullmatch(r"[1-9][0-9]*x[1-9][0-9]*", size) or type(count) is not int or count <= 0
        for size, count in sizes.items()
    ):
        raise ValueError("invalid decoded_sizes")
    if sizes != counts:
        raise ValueError("decoded_sizes does not match timeline.jsonl")


def verify_timeline(path, cell, manifest, video):
    """Count the grader's steady frames separately from all decoded frames."""
    sizes, steady = Counter(), Counter()
    frames = []
    unreadable, previous, newest = 0, -1, -1
    warmup = POLICY["warmup_s"] * FPS
    end = warmup + POLICY["duration_s"][cell.scenario] * FPS
    seen_steady = False
    with path.open() as stream:
        for index, line in enumerate(stream):
            row = json.loads(line)
            at, frame = row["capture_ms"], row["frame_id"]
            if (type(row["capture_index"]) is not int or row["capture_index"] != index
                    or type(at) not in (int, float) or not 0 <= at < math.inf or at <= previous):
                raise ValueError("invalid timeline.jsonl capture_index or capture_ms")
            previous = at
            if frame is None:
                scored = seen_steady or at >= POLICY["warmup_s"] * 1000
            else:
                if type(frame) is not int or not 0 <= frame < end:
                    raise ValueError("invalid timeline.jsonl frame_id")
                scored = frame >= warmup
                seen_steady |= scored
            if row["phase"] != ("steady" if scored else "warmup"):
                raise ValueError("invalid timeline.jsonl phase")
            fresh = frame is not None and frame > newest
            if row.get("fresh") is not fresh:
                raise ValueError("invalid timeline.jsonl fresh flag")
            if fresh:
                newest = frame
            for key in ("latency_ms", "lip_sync_ms"):
                value = row.get(key, KeyError)
                if value is not None and (type(value) not in (int, float) or not math.isfinite(value)):
                    raise ValueError(f"invalid timeline.jsonl {key}")
            if (row["latency_ms"] is None) != (frame is None) or (frame is None and row["lip_sync_ms"] is not None):
                raise ValueError("timeline.jsonl delays disagree with frame_id")
            if frame is not None:
                # Computing the source time as frame * 1000 / FPS can round one ULP differently.
                source_ms = frame * FRAME_MS
                if not math.isclose(row["latency_ms"], at - source_ms, rel_tol=0, abs_tol=math.ulp(source_ms)):
                    raise ValueError("timeline.jsonl latency_ms disagrees with capture_ms and frame_id")
            width, height = row["width"], row["height"]
            if type(width) is not int or type(height) is not int or not (0 < width <= 1280 and 0 < height <= 720):
                raise ValueError("invalid timeline.jsonl frame size")
            frames.append((at, width, height))
            size = f"{width}x{height}"
            sizes[size] += 1
            if scored:
                steady[size] += 1
                unreadable += frame is None
    histogram = video["resolution_histogram"]
    if histogram != dict(steady) or any(type(count) is not int for count in histogram.values()):
        raise ValueError("resolution_histogram does not match timeline.jsonl")
    if unreadable != video["unreadable_frames"]:
        raise ValueError("unreadable_frames does not match timeline.jsonl")
    native_resolution(sizes, manifest.get("decoded_sizes"))
    return frames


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


@dataclass(frozen=True)
class VerifiedSeed:
    hashes: dict[str, str]
    manifest: dict
    impairment: dict
    presentation: dict
    report: dict
    values: dict


def verify_seed(path: Path, cell: Cell, seed: int, *, root=None, diagnostic=False, preview=False) -> VerifiedSeed:
    """Judge only the evidence retained after grading, at every bundle boundary."""
    hashes = verify_files(path, EVIDENCE, cell.profile(seed), root=root, allow_receipt=diagnostic or preview,
                          min_idle_pct=POLICY["min_idle_pct"])
    manifest, impairment, shown, report = (json.loads((path / name).read_text()) for name in
                                           ("adapter.json", "impairment.report.json", "presentation.json", "report.json"))
    # Browser capture clocks were checked live. Native hand-off clocks ship with the bundle.
    clocks = impairment if cell.presentation == "browser" else shown.get("raw_timestamps", {})
    verdict = transport.verify(cell, seed, manifest, impairment, clocks, diagnostic=diagnostic)
    if verdict != impairment.get("verdict"):
        raise ValueError("impairment.report.json does not support its verdict")
    transport.verify_wire(cell, impairment, path / "wire_series.jsonl")
    values = metrics(report, cell.dynamic)
    frames = verify_timeline(path / "timeline.jsonl", cell, manifest, report["video"])
    presentation.verify_presentation(cell, seed, manifest, impairment, shown, len(frames))
    if cell.presentation == "runner":
        played, _ = presentation.project(clocks, seed)
        for frame, expected in zip(played["video"], frames, strict=True):
            if (frame["capture_ms"] - clocks["origin_ms"], frame["width"], frame["height"]) != expected:
                raise ValueError("native presentation.json frame does not match timeline.jsonl")
    if cell.scenario == "clean":
        clean(report, values)
    return VerifiedSeed(hashes, manifest, impairment, shown, report, values)


def index(root: Path, completed: dict[tuple[Cell, int], dict], contention_reruns=()):
    """Only the runner adds a receipt after successful capture, verification and grading."""
    cells = {}
    for cell, found in reports(root, completed, matrix(), SEEDS, fingerprint):
        runs = [metrics(report, cell.dynamic) for report in found]
        cells[str(cell.path)] = {key: summarize([run[key] for run in runs]) for key in runs[0]}
    return dict(epoch=EPOCH, schema_version=SCHEMA_VERSION, seeds=SEEDS, policy=POLICY,
                contention_reruns=list(contention_reruns), cells=cells)
