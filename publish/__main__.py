"""Publish a finished run, or lay out local data in the same shape for the site."""

import argparse
import hashlib
import json
import subprocess
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

from grader.voice import registry
from grader.av import registry as av_registry
from runner.bundle import regular

from . import diff, report, run, synthetic, synthetic_voice, voice
from .store import Bucket, encode

# Each suite has its own matrix, folder and pointer, so neither can hold up or change the other's results.
SUITES = {suite.SUITE: suite for suite in (run, voice)}


def selected_registry():
    """Select the epoch registry named by the command's suite before importing epoch data."""
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--suite", choices=SUITES)
    parser.add_argument("--epoch", type=int)
    args, _ = parser.parse_known_args()
    if args.suite == "voice":
        return registry
    if args.suite == "av":
        return av_registry
    if args.epoch in registry.SELECTABLE and args.epoch not in av_registry.SELECTABLE:
        return registry
    return av_registry


def pointer(suite, description: dict, held: dict | None) -> dict | None:
    """Put a run at the front of its suite's history, or return None if it is already there."""
    entry = {key: description[key] for key in ("run_id", "started_at", "epoch", "schema_version", "commit")}
    entry["run"] = f"{suite.FOLDER}/{description['run_id']}/run.json"
    history = held["runs"] if held else []
    if entry in history:
        return None
    if history and entry["started_at"] <= history[0]["started_at"]:
        raise ValueError(f"{entry['run_id']} is not newer than the latest run, {history[0]['run_id']}")
    return dict(format=run.FORMAT, suite=suite.SUITE, kind=description["kind"], runs=[entry, *history])


def nothing(suite) -> dict:
    """Point at no runs, which is what the site gets before a suite's first."""
    return dict(format=run.FORMAT, suite=suite.SUITE, kind="published", runs=[])


def verify(suite, root: Path, run_id: str, commit: str, host: dict) -> tuple[dict, dict[str, str]]:
    """Return a complete run's description and every file's hash, or refuse it."""
    captures, hashes = suite.check(root)
    index = json.loads((root / "index.json").read_text())
    if not isinstance(index, dict):
        raise ValueError("index.json must be an object")
    contention_reruns = run.validate_contention_reruns(index.get("contention_reruns"))
    return suite.describe(captures, {}, run_id, commit, "published", host,
                          contention_reruns=contention_reruns), hashes


def publish(suite, root: Path, bucket: Bucket, run_id: str, commit: str, host: dict):
    """Upload a run that passes every check, then point its suite's latest at it. Safe to repeat."""
    if suite is run and av_registry.SELECTED.number != av_registry.ACTIVE:
        raise ValueError("a staged A/V epoch is a rehearsal, so it cannot be published")
    if suite is voice and registry.SELECTED.number != registry.ACTIVE:
        raise ValueError("a staged Voice epoch is a rehearsal, so it cannot be published")
    description, hashes = verify(suite, root, run_id, commit, host)
    held, version = bucket.read(suite.LATEST)
    latest = pointer(suite, description, held)
    prefix = f"{suite.FOLDER}/{run_id}"
    generated = report.build_report(description, root, prefix)
    index = (root / "index.json").read_bytes()
    described = encode(description)
    listing = {name: dict(sha256=value, bytes=(root / name).stat().st_size) for name, value in hashes.items()}
    for name, body in (("index.json", index), ("run.json", described)):
        listing[name] = dict(sha256=hashlib.sha256(body).hexdigest(), bytes=len(body))
    for name, body in generated.items():
        listing[name] = dict(sha256=hashlib.sha256(body).hexdigest(), bytes=len(body))
    manifest_key = f"{prefix}/files.json"
    existing, _ = bucket.read(manifest_key)
    if existing is not None and existing != listing:
        raise FileExistsError(f"{manifest_key} is already published with other contents")
    bucket.create_all({f"{prefix}/{name}": root / name for name in hashes})
    for name, body in generated.items():
        bucket.create(f"{prefix}/{name}", body)
    bucket.create(manifest_key, encode(listing))
    bucket.create(f"{prefix}/index.json", index)
    # A run exists once run.json does, so an interrupted upload never looks finished.
    bucket.create(f"{prefix}/run.json", described)
    if latest:
        bucket.replace(suite.LATEST, latest, version)


def pull(bucket: Bucket, output: Path):
    """Download what the site builds from: every suite's pointer, and each run's description."""
    for suite in SUITES.values():
        held, _ = bucket.read(suite.LATEST)
        held = held or nothing(suite)
        for entry in held["runs"]:
            description, _ = bucket.read(entry["run"])
            if not description:
                raise ValueError(f"missing {entry['run']}")
            write(output / entry["run"], description)
        write(output / suite.LATEST, held)


def preview(suite, output: Path, bundles: list[Path], gaps: dict, run_id: str, commit: str, seeds: list[int] | None = None):
    """Combine diagnostic bundles for a local look. The result can never be published."""
    captures, sources, seeds = {}, {}, seeds or suite.SEEDS
    for bundle in bundles:
        for cell in suite.matrix():
            if all((bundle / cell.path / str(seed)).is_dir() for seed in seeds):
                captures[cell] = {seed: suite.capture(bundle, cell, seed, preview=True)[1] for seed in seeds}
                sources[cell] = bundle / cell.path
    gaps = {cell: dict(status="missing", reason="Not in this run") for cell in suite.matrix() if cell not in captures} | gaps
    lay_out(suite, output, suite.describe(captures, gaps, run_id, commit, "preview", run.machine(), seeds), sources)


def lay_out(suite, output: Path, description: dict, sources: dict):
    """Write the published layout on disk, linking to the evidence instead of copying it."""
    held = json.loads((output / suite.LATEST).read_text()) if (output / suite.LATEST).exists() else None
    # An empty list has no kind of its own.
    latest = pointer(suite, description, held if held and held["runs"] else None)
    if not latest:
        raise FileExistsError(description["run_id"])
    root = output / suite.FOLDER / description["run_id"]
    for cell, source in sources.items():
        (root / cell.path).parent.mkdir(parents=True, exist_ok=True)
        (root / cell.path).symlink_to(source.resolve())
    write(root / "run.json", description)
    write(output / suite.LATEST, latest)
    for other in SUITES.values():
        if not (output / other.LATEST).exists():
            write(output / other.LATEST, nothing(other))


def write(path: Path, value: dict):
    """Write JSON where its folder may not exist yet."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(encode(value))


def gap(suite, text: str) -> tuple:
    """Parse <cell>=<status>:<reason>."""
    path, _, state = text.partition("=")
    status, _, reason = state.partition(":")
    cell = next((cell for cell in suite.matrix() if str(cell.path) == path), None)
    if not cell or status not in run.GAPS or not reason:
        raise ValueError(f"expected <cell>={'|'.join(run.GAPS)}:<reason>, got {text!r}")
    return cell, dict(status=status, reason=reason)


def git(*command: str) -> str:
    return subprocess.check_output(["git", *command], text=True).strip()


def named(run_id: str) -> str:
    """Return the full commit that a run ID names."""
    run.started_at(run_id)
    return git("rev-parse", "--verify", f"{run_id.rpartition('-')[2]}^{{commit}}")


def measured(run_id: str) -> str:
    """Return the commit a run measured. Its checkout may have moved on, say to fix an upload, but not aside."""
    if git("status", "--porcelain"):
        raise ValueError("the checkout has local changes")
    commit = named(run_id)
    if git("merge-base", commit, "HEAD") != commit:
        raise ValueError(f"the checkout does not contain {commit}, which run {run_id} measured")
    return commit


def main():
    selected = selected_registry()
    parser = argparse.ArgumentParser(prog="python3 -m publish", description=__doc__)
    selected.choose(parser)
    commands = parser.add_subparsers(dest="command", required=True)

    def add(name, text, *, suite=True):
        command = commands.add_parser(name, help=text)
        selected.choose(command)
        if suite:
            command.add_argument("--suite", choices=SUITES, default="av", help="what the bundle measured (default: %(default)s)")
        return command

    for name, text in (("check", "verify a finished run on the host that measured it, and describe that host"),
                       ("upload", "verify a finished run, upload it, and point its suite's latest at it")):
        command = add(name, text)
        command.add_argument("bundle", type=Path, help="runner output, in a folder named after its run ID")
    command.add_argument("host", type=Path, help="what `check` printed on the host that measured")
    add("pull", "download what the site builds from", suite=False).add_argument("output", type=Path)
    command = add("diff", "compare two compatible runs and report non-overlapping seed-range shifts", suite=False)
    command.add_argument("old_run", type=Path)
    command.add_argument("new_run", type=Path)
    command.add_argument("--out-json", type=Path)
    command.add_argument("--out-md", type=Path)
    command = add("preview", "lay out diagnostic bundles for a local site")
    command.add_argument("output", type=Path)
    command.add_argument("bundles", type=Path, nargs="+")
    command.add_argument("--run-id", required=True)
    command.add_argument("--seed", type=int, action="append", help="show only this seed. Repeat for more (default: all)")
    command.add_argument("--gap", action="append", default=[], metavar="CELL=STATUS:REASON")
    command = add("report", "generate the newest static reports for each suite", suite=False)
    command.add_argument("data_dir", type=Path)
    command.add_argument("out_dir", type=Path)
    add("synthetic", "lay out made-up runs for tests and hosted previews", suite=False).add_argument("output", type=Path)
    args = parser.parse_args()
    suite = SUITES.get(getattr(args, "suite", None))
    if args.command in ("check", "upload"):
        if args.bundle.is_symlink():
            raise ValueError("refusing a symlinked bundle")
        if args.command == "upload" and not regular(args.host):
            raise ValueError("expected host.json to be a regular file without links")
        run_id = args.bundle.resolve().name
        if args.command == "check":
            host = run.machine()
            # First, because a run that a fixed publisher would accept still needs it, and only this host can tell.
            print(json.dumps(host), flush=True)
            verify(suite, args.bundle, run_id, measured(run_id), host)
        else:
            commit = measured(run_id)
            publish(suite, args.bundle, Bucket(), run_id, commit, run.handed_over(args.host.read_text()))
    elif args.command == "pull":
        pull(Bucket(), args.output)
    elif args.command == "diff":
        result = diff.compare(json.loads(args.old_run.read_text()), json.loads(args.new_run.read_text()))
        if args.out_json:
            write(args.out_json, result)
        if args.out_md:
            args.out_md.parent.mkdir(parents=True, exist_ok=True)
            args.out_md.write_text(diff.markdown(result))
        if not args.out_json and not args.out_md:
            print(json.dumps(result, allow_nan=False))
    elif args.command == "preview":
        gaps = dict(gap(suite, text) for text in args.gap)
        preview(suite, args.output, args.bundles, gaps, args.run_id, named(args.run_id), args.seed)
    elif args.command == "report":
        report.generate(args.data_dir, args.out_dir, SUITES.values())
    else:
        # Encode each synthetic A/V clip duration once before fanning out all runs in parallel so FFmpeg
        # never duplicates work across workers while every run still builds concurrently.
        clips = synthetic.prewarm_clips()
        made_up = [(suite, source, each) for suite, source in ((run, synthetic), (voice, synthetic_voice)) for each in source.RUNS]
        with ProcessPoolExecutor(len(made_up)) as pool:
            jobs = [
                pool.submit(source.made, args.output, *each, clips) if source is synthetic else pool.submit(source.made, args.output, *each)
                for _, source, each in made_up
            ]
            for (suite, _, _), job in zip(made_up, jobs):
                lay_out(suite, args.output, *job.result())


if __name__ == "__main__":
    main()
