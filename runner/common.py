"""Suite-independent benchmark primitives and epoch-1 device policy."""

from __future__ import annotations

import json
import os
import stat
import tomllib
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Literal, NamedTuple

from grader.av import registry

ROOT = Path(__file__).resolve().parents[1]
POLICY = registry.policy()
# Epoch 1 predates the choice of clip.
CLIP = POLICY.get("clip", "sintel")
MOQ_REV = json.loads((ROOT / "flake.lock").read_text())["nodes"]["moq"]["locked"]["rev"]
SEEDS = (1, 2, 3)

Presentation = Literal["runner", "browser"]
Mode = Literal["sender", "receiver"]
DEVICE = POLICY["presentation"]


def near(value, expected, tolerance):
    return type(value) in (int, float) and abs(value - expected) <= tolerance


def check_speaker(observed):
    if not isinstance(observed, dict):
        raise ValueError("missing the browser's presentation delays")
    if not near(observed.get("audio_output_ms"), DEVICE["audio_output_ms"], DEVICE["audio_tolerance_ms"]):
        raise ValueError(f"expected {DEVICE['audio_output_ms']} ms of audio output, got {observed.get('audio_output_ms')}")


def speaker(blocks):
    return [{**block, "capture_ms": block["capture_ms"] + DEVICE["audio_output_ms"]} for block in blocks]


@contextmanager
def staged(output: Path, *, diagnostic=False, resume=False):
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
            allowed = {*hashes, ".verified.json"}
            for entry in final.iterdir():
                if entry.name not in allowed or entry.is_symlink() or not entry.is_file():
                    raise ValueError(f"refusing to replace unexpected diagnostic entry: {entry}")
            final.rename(destination.parent / "invalid")
        destination.rename(final)

# Evidence helpers shared by A/V and Voice publishers. Importing this module reads only the epoch-1 policy.
import hashlib
import math
from collections import Counter
from statistics import median, quantiles

MAY_BE_EMPTY = ("timeline.jsonl", "voice-timeline.jsonl")


def summarize(values):
    if None in values:
        return None
    low, _, high = quantiles(values, n=4, method="inclusive")
    return dict(median=median(values), iqr=high - low, min=min(values), max=max(values))


DEFAULT_EVIDENCE = ("profile.toml", "adapter.json", "impairment.report.json", "presentation.json", "host.jsonl", "wire_series.jsonl", "report.json", "timeline.jsonl", "comparison.mp4")

def regular(path: Path) -> bool:
    """Evidence must have its own inode, even when a link points inside the bundle."""
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    return stat.S_ISREG(info.st_mode) and info.st_nlink == 1


def fingerprint(path: Path, required=DEFAULT_EVIDENCE, *, root: Path | None = None):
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
    from . import host
    host.verify_log(path / "host.jsonl", min_idle_pct)
    return hashes


def reports(root: Path, completed: dict, cells, seeds, fingerprint):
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


import re
PIN = re.compile(r"(?:v?\d+(?:\.\d+){2,3}(?:[-+][\w.+-]+)?|[0-9a-f]{40})")

