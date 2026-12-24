"""Publish a finished run, or lay out local data in the same shape for the site."""

import argparse
import hashlib
import json
import subprocess
from pathlib import Path

from grader.report import EPOCH
from runner.matrix import SEEDS, Cell, matrix
from . import run, synthetic
from .store import Bucket, encode

LATEST = "latest.json"


def pointer(description: dict, held: dict | None) -> dict | None:
    """Put a run at the front of the history, or return None if it is already there."""
    entry = {key: description[key] for key in ("run_id", "started_at", "epoch", "schema_version", "commit")}
    entry["run"] = f"{folder(description['run_id'])}/run.json"
    history = held["runs"] if held else []
    if entry in history:
        return None
    if history and entry["started_at"] <= history[0]["started_at"]:
        raise ValueError(f"{entry['run_id']} is not newer than the latest run, {history[0]['run_id']}")
    return dict(format=run.FORMAT, suite="av", kind=description["kind"], runs=[entry, *history])


def folder(run_id: str) -> str:
    """Name the immutable folder of a run."""
    return f"runs/{EPOCH}/{run_id}"


def verify(root: Path, run_id: str, commit: str) -> tuple[dict, dict[str, str]]:
    """Return a complete run's description and every file's hash, or refuse it."""
    captures, hashes = run.check(root)
    return run.describe(captures, {}, run_id, commit, "published"), hashes


def publish(root: Path, bucket: Bucket, run_id: str, commit: str):
    """Upload a run that passes every check, then point latest.json at it. Safe to repeat."""
    description, hashes = verify(root, run_id, commit)
    held, version = bucket.read(LATEST)
    latest = pointer(description, held)
    prefix = folder(run_id)
    index = (root / "index.json").read_bytes()
    described = encode(description)
    listing = {name: dict(sha256=value, bytes=(root / name).stat().st_size) for name, value in hashes.items()}
    for name, body in (("index.json", index), ("run.json", described)):
        listing[name] = dict(sha256=hashlib.sha256(body).hexdigest(), bytes=len(body))
    bucket.create_all({f"{prefix}/{name}": root / name for name in hashes})
    bucket.create(f"{prefix}/files.json", encode(listing))
    bucket.create(f"{prefix}/index.json", index)
    # A run exists once run.json does, so an interrupted upload never looks finished.
    bucket.create(f"{prefix}/run.json", described)
    if latest:
        bucket.replace(LATEST, latest, version)


def pull(bucket: Bucket, output: Path):
    """Download what the site builds from: the pointer and each run's description."""
    held, _ = bucket.read(LATEST)
    if not held:
        raise ValueError("nothing is published yet")
    for entry in held["runs"]:
        description, _ = bucket.read(entry["run"])
        if not description:
            raise ValueError(f"missing {entry['run']}")
        write(output / entry["run"], description)
    write(output / LATEST, held)


def preview(output: Path, bundles: list[Path], gaps: dict[Cell, dict], run_id: str, commit: str):
    """Combine diagnostic bundles for a local look. The result can never be published."""
    captures, sources = {}, {}
    for bundle in bundles:
        for cell in matrix():
            if all((bundle / cell.path / str(seed)).is_dir() for seed in SEEDS):
                captures[cell] = {seed: run.capture(bundle, cell, seed)[1] for seed in SEEDS}
                sources[cell] = bundle / cell.path
    gaps = {cell: dict(status="missing", reason="Not in this run") for cell in matrix() if cell not in captures} | gaps
    lay_out(output, run.describe(captures, gaps, run_id, commit, "preview"), sources)


def lay_out(output: Path, description: dict, sources: dict[Cell, Path]):
    """Write the published layout on disk, linking to the evidence instead of copying it."""
    held = json.loads((output / LATEST).read_text()) if (output / LATEST).exists() else None
    latest = pointer(description, held)
    if not latest:
        raise FileExistsError(description["run_id"])
    root = output / folder(description["run_id"])
    for cell, source in sources.items():
        (root / cell.path).parent.mkdir(parents=True, exist_ok=True)
        (root / cell.path).symlink_to(source.resolve())
    write(root / "run.json", description)
    write(output / LATEST, latest)


def write(path: Path, value: dict):
    """Write JSON where its folder may not exist yet."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(encode(value))


def gap(text: str) -> tuple[Cell, dict]:
    """Parse <cell>=<status>:<reason>."""
    path, _, state = text.partition("=")
    status, _, reason = state.partition(":")
    cell = next((cell for cell in matrix() if str(cell.path) == path), None)
    if not cell or status not in run.GAPS or not reason:
        raise argparse.ArgumentTypeError(f"expected <cell>={'|'.join(run.GAPS)}:<reason>, got {text!r}")
    return cell, dict(status=status, reason=reason)


def head() -> str:
    """Return the checked-out commit, refusing local edits that the commit would not describe."""
    if subprocess.check_output(["git", "status", "--porcelain"], text=True).strip():
        raise ValueError("the checkout has local changes")
    return subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()


def main():
    parser = argparse.ArgumentParser(prog="python3 -m publish", description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for name, text in (("check", "verify a finished run without uploading it"),
                       ("upload", "verify a finished run, upload it, and point latest.json at it")):
        command = commands.add_parser(name, help=text)
        command.add_argument("bundle", type=Path, help="runner output, in a folder named after its run ID")
    commands.add_parser("pull", help="download what the site builds from").add_argument("output", type=Path)
    command = commands.add_parser("preview", help="lay out diagnostic bundles for a local site")
    command.add_argument("output", type=Path)
    command.add_argument("bundles", type=Path, nargs="+")
    command.add_argument("--run-id", required=True)
    command.add_argument("--gap", type=gap, action="append", default=[], metavar="CELL=STATUS:REASON")
    commands.add_parser("synthetic", help="lay out made-up runs for tests and hosted previews").add_argument("output", type=Path)
    args = parser.parse_args()
    if args.command == "check":
        verify(args.bundle, args.bundle.resolve().name, head())
    elif args.command == "upload":
        publish(args.bundle, Bucket(), args.bundle.resolve().name, head())
    elif args.command == "pull":
        pull(Bucket(), args.output)
    elif args.command == "preview":
        commit = subprocess.check_output(["git", "rev-parse", args.run_id.rpartition("-")[2]], text=True).strip()
        preview(args.output, args.bundles, dict(args.gap), args.run_id, commit)
    else:
        synthetic.site(args.output, lay_out)


if __name__ == "__main__":
    main()
