"""Summaries are computed only over complete, validated three-seed cells."""

import hashlib
import json
import math
import os
import re
import stat
from collections import Counter
from contextlib import contextmanager
from dataclasses import dataclass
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


def regular(path: Path) -> bool:
    """Evidence must have its own inode, even when a link points inside the bundle."""
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    return stat.S_ISREG(info.st_mode) and info.st_nlink == 1


def fingerprint(path: Path, required=EVIDENCE, *, root: Path | None = None) -> dict[str, str]:
    """Bind successful verification to the exact raw evidence that will ship."""
    directory = path if root is None else root
    relative = path.relative_to(directory)
    if ".." in relative.parts or directory.is_symlink():
        raise ValueError(f"unsafe evidence path: {path}")
    for part in relative.parts:
        directory /= part
        if directory.is_symlink():
            raise ValueError(f"symlink in evidence path: {path}")
    result = {}
    for name in required:
        file = path / name
        if file.parent != path or not regular(file) or (not file.stat().st_size and name not in MAY_BE_EMPTY):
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
            if fingerprint(path, root=root) != completed[cell, seed]:
                raise ValueError(f"changed evidence: {path}")
            found.append(json.loads((path / "report.json").read_text()))
        yield cell, found


@contextmanager
def staged(output: Path, *, diagnostic=False, resume=False):
    """Only a complete unfiltered run renames its entire bundle into place."""
    if os.path.lexists(output):
        if not resume:
            raise FileExistsError(output)
        if output.is_symlink() or not output.is_dir() or os.path.lexists(output / "index.json"):
            raise ValueError(f"cannot resume a published or invalid destination: {output}")
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=output.parent) as folder:
        yield Path(folder)
        if not diagnostic and not resume:
            Path(folder, "bundle").rename(output)


def selectors(value):
    """Accept existing scalar calls and repeated CLI selectors alike."""
    if value is None:
        return None
    return {value} if isinstance(value, str) else set(value)


def selected_seeds(requested, allowed):
    if requested is None:
        return allowed
    if not requested or not set(requested) <= set(allowed):
        raise ValueError(f"select deterministic seeds from {allowed}")
    return tuple(dict.fromkeys(requested))


def diagnostic_flags(parser, seeds):
    parser.add_argument("--seed", dest="seeds", action="append", type=int, choices=seeds,
                        help="measure only this seed (repeatable, diagnostic)")
    parser.add_argument("--keep-failed", action="store_true", help="retain failed work beside output (diagnostic)")
    parser.add_argument("--resume", action="store_true", help="reuse verified diagnostic seeds, never publish")


def diagnostic_source_identity() -> str | None:
    """Identify the active MoQ source so resume cannot reuse another checkout."""
    source = os.environ.get("BENCH_MOQ_SRC")
    revision = os.environ.get("BENCH_MOQ_REVISION")
    native = os.environ.get("BENCH_MOQ_NATIVE")
    if native:
        try:
            native_revision = Path(native, "revision").read_text().strip()
        except OSError:
            native_revision = None
        if native_revision:
            revision = native_revision
    if source or revision:
        return json.dumps({"source": source, "revision": revision}, sort_keys=True, separators=(",", ":"))
    return None


@dataclass(frozen=True)
class Diagnostic:
    output: Path
    keep_failed: bool
    min_latency_ms: int | None
    max_latency_ms: int | None
    source_identity: str | None = None

    def receipt(self, hashes):
        # An unsupported bound may leave no trace in the runtime manifest.
        return dict(evidence=hashes, min_latency_ms=self.min_latency_ms, max_latency_ms=self.max_latency_ms,
                    source_identity=self.source_identity)

    def seed_path(self, cell, seed):
        path = self.output / cell.path / str(seed)
        if path.resolve() != self.output.resolve() / cell.path / str(seed):
            raise ValueError(f"symlink in diagnostic path: {path}")
        receipt = path / ".verified.json"
        if path.exists() and not regular(receipt):
            raise ValueError(f"unrecognized diagnostic directory: {path}")
        return path

    def pending(self, jobs, verify):
        """Reuse only previously accepted, unchanged evidence that passes today's checks."""
        for cell, seed in jobs:
            path = self.seed_path(cell, seed)
            if path.exists():
                try:
                    saved = json.loads((path / ".verified.json").read_text())
                    if saved == self.receipt(verify(path, cell, seed)):
                        print(f"Reusing {path}", flush=True)
                        continue
                except (ValueError, KeyError, TypeError, IndexError, AttributeError, FileNotFoundError) as error:
                    print(f"Rechecking {path} failed: {error}", flush=True)
            yield cell, seed

    def save(self, destination, cell, seed, hashes):
        (destination / ".verified.json").write_text(json.dumps(self.receipt(hashes)))
        final = self.seed_path(cell, seed)
        final.parent.mkdir(parents=True, exist_ok=True)
        if final.exists():
            # Only discard files this suite produces, never a user's notes or nested captures.
            allowed = {*hashes, ".verified.json"}
            for entry in final.iterdir():
                if entry.name not in allowed or entry.is_symlink() or not entry.is_file():
                    raise ValueError(f"refusing to replace unexpected diagnostic entry: {entry}")
            final.rename(destination.parent / "invalid")
        destination.rename(final)


def index(root: Path, completed: dict[tuple[Cell, int], dict], contention_reruns=()):
    """Only the runner adds a receipt after successful capture, verification and grading."""
    cells = {}
    for cell, found in reports(root, completed, matrix(), SEEDS, fingerprint):
        runs = [metrics(report, cell.dynamic) for report in found]
        cells[str(cell.path)] = {key: summarize([run[key] for run in runs]) for key in runs[0]}
    return dict(epoch=EPOCH, schema_version=SCHEMA_VERSION, seeds=SEEDS, policy=POLICY,
                contention_reruns=list(contention_reruns), cells=cells)
