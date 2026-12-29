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
from grader.y4m import FPS
from . import host, presentation, transport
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


def verify_files(path, required, profile, *, root, allow_receipt, min_idle_pct):
    """Hash exactly what ships. Only diagnostic directories can contain a local receipt."""
    hashes = fingerprint(path, required, root=root)
    extra = {file.name for file in path.iterdir()} - hashes.keys()
    receipt = path / ".verified.json"
    if allow_receipt and regular(receipt):
        extra.discard(receipt.name)
    if extra:
        raise ValueError(f"unexpected files: {sorted(extra)}")
    if (path / "profile.toml").read_text() != profile:
        raise ValueError("profile.toml is not this cell's profile")
    host.verify_log(path / "host.jsonl", min_idle_pct)
    return hashes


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

    def pending(self, jobs, verify, *, reused=None):
        """Reuse only previously accepted, unchanged evidence that passes today's checks."""
        for cell, seed in jobs:
            path = self.seed_path(cell, seed)
            if path.exists():
                try:
                    saved = json.loads((path / ".verified.json").read_text())
                    verified = verify(path, cell, seed)
                except (ValueError, KeyError, TypeError, IndexError, AttributeError, FileNotFoundError) as error:
                    print(f"Rechecking {path} failed: {error}", flush=True)
                else:
                    if saved == self.receipt(verified.hashes):
                        if reused is not None:
                            reused(cell, verified)
                        print(f"Reusing {path}", flush=True)
                        continue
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
