"""Run the entire epoch, or collect non-publishable evidence for a diagnostic subset."""

import argparse
import json
import inspect
import os
import sys
from dataclasses import replace
from functools import partial
from itertools import product
from pathlib import Path

from grader import perceptual
from grader.av import registry
from grader.stamp import default_cache
from grader.y4m import FPS, Video
from . import host
from .batch import measure
from .build import build
from .bundle import (TRANSPORT, Diagnostic, diagnostic_flags, diagnostic_source_identity, index,
                     metrics, selected_seeds, selectors, staged, verify_seed)
from .common import CLIP
from .host import exclusive, wait_for_quiet
from .matrix import GROUPS, POLICY, PRESETS, ROOT, ROWS, SEEDS, matrix
from .netns import check_support, mismatch
from .stamped import av_inputs
from .transport import capture


def step_options(cell, work):
    """Give each grader the applied media-link steps on the same clock as the frames."""
    if not cell.dynamic:
        return ()
    report = json.loads((work / "evidence/impairment.report.json").read_text())
    if cell.profile_data(1).get(cell.direction, {}).get("cross_traffic") is not None:
        evidence = report.get("cross_traffic")
        if not isinstance(evidence, dict):
            raise ValueError("dynamic cross-traffic cell requires evidence")
        origin = report["origin_ms"]
        return ("--drop-ms", str(evidence["scheduled_start_ms"] - origin),
                "--recovery-ms", str(evidence["scheduled_stop_ms"] - origin))
    steps = [step["applied_ms"] - report["origin_ms"] for step in report["steps"] if step["direction"] == cell.direction]
    if len(steps) != 2:
        raise ValueError("dynamic cell requires one drop and one recovery step")
    return "--drop-ms", str(steps[0]), "--recovery-ms", str(steps[1])


def rejection(cell, seed, path: Path) -> str:
    """Summarize a rejected capture, even when its scores are what is broken."""
    def read(name, extract):
        try:
            return extract(json.loads((path / name).read_text()))
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            return None

    values = read("report.json", lambda report: metrics(report, cell.dynamic)) or {}
    summary = {key: values[key] for key in (
        "video.frames_received_pct", "video.vmaf.mean",
        "audio.audio_coverage_pct", "audio.silence_pct", "audio.underruns", "audio.visqol_mos",
    ) if key in values}
    player = read("adapter.json", lambda manifest: manifest.get("player"))
    return f"cell={cell.path} seed={seed} summary={summary} player={player}"


def accept(cell, seed, work: Path, destination: Path, *, diagnostic=False):
    """Assemble the final seed before checking it, exactly as resume and publish will."""
    for name in TRANSPORT:
        (work / "evidence" / name).rename(destination / name)
    try:
        return verify_seed(destination, cell, seed, diagnostic=diagnostic).hashes
    except ValueError as error:
        error.add_note(rejection(cell, seed, destination))
        raise


def recheck(path, cell, seed):
    verified = verify_seed(path, cell, seed, diagnostic=True)
    # The publisher also reads marked preview bundles. A resumed measurement cannot be one.
    if "synthetic" in verified.manifest:
        raise mismatch("synthetic", "absent", verified.manifest["synthetic"], "synthetic live observation")
    return verified


def select(adapter, suite, scenario, mode):
    adapters, scenarios = selectors(adapter), selectors(scenario)
    cells = [cell for cell in matrix() if adapters is None or cell.adapter in adapters]
    selected = {cell for cell in cells if (suite is None or cell.group == suite)
                and (scenarios is None or cell.scenario in scenarios) and (mode is None or cell.mode == mode)}
    # A relay has just one Clean baseline, even for receiver diagnostics.
    rows = {cell.adapter for cell in selected}
    return [cell for cell in cells if cell in selected or
            (cell.adapter in rows and cell.scenario == "clean" and
             (mode is None or cell.mode == mode or mode not in ROWS[cell.adapter].modes("clean")))]


def run(output: Path, adapter=None, scenario=None, preset=None, min_latency_ms=None, max_latency_ms=None,
        *, suite=None, mode=None, seeds=None, keep_failed=False, resume=False, cache=None, epoch=None):
    if epoch is not None and epoch != registry.SELECTED.number:
        raise ValueError(f"runner epoch {epoch} does not match selected A/V epoch {registry.SELECTED.number}")
    if preset is not None:
        bound = PRESETS[preset]
        if min_latency_ms is None:
            min_latency_ms = bound.get("min_latency_ms")
        if max_latency_ms is None:
            max_latency_ms = bound.get("max_latency_ms")
    if min_latency_ms is not None and min_latency_ms < 0:
        raise ValueError("min_latency_ms must be non-negative")
    if max_latency_ms is not None and max_latency_ms < 0:
        raise ValueError("max_latency_ms must be non-negative")
    if min_latency_ms is not None and max_latency_ms is not None and min_latency_ms > max_latency_ms:
        raise ValueError("min_latency_ms must not exceed max_latency_ms")
    custom_latency = preset is not None or min_latency_ms is not None or max_latency_ms is not None
    cells = select(adapter, suite, scenario, mode)
    diagnostic = None
    if custom_latency or keep_failed or resume or any(value is not None for value in (adapter, suite, mode, scenario, seeds)):
        diagnostic = Diagnostic(output, keep_failed, min_latency_ms, max_latency_ms, diagnostic_source_identity())
    requested = selected_seeds(seeds, SEEDS)
    if custom_latency:
        cells = [
            cell if cell.scenario == "clean" else replace(cell, min_latency_ms=min_latency_ms, max_latency_ms=max_latency_ms)
            for cell in cells
        ]
        for cell in cells:
            eff_min, eff_max = cell.latency_budget
            if eff_min is not None and eff_max is not None and eff_min > eff_max:
                raise ValueError(f"{cell.scenario}: min_latency_ms ({eff_min}) must not exceed max_latency_ms ({eff_max})")
    if not cells:
        raise ValueError("empty matrix")
    for name in {cell.adapter for cell in cells}:
        executable = ROOT / "adapters" / name / "run"
        if not executable.is_file() or not os.access(executable, os.X_OK):
            raise FileNotFoundError(executable)

    if cache is not None:
        os.environ["BENCH_CACHE_DIR"] = str(cache)
    cache = cache or default_cache()
    with exclusive(), staged(output, diagnostic=diagnostic, resume=resume) as stage:
        jobs = product(cells, requested)
        if resume:
            jobs = list(diagnostic.pending(jobs, recheck))
            if not jobs:
                return
            cells = {cell for cell, _ in jobs}
        build(ROOT / "adapters" / cell.adapter / "run" for cell in cells)
        bundle = stage / "bundle"
        versions, sources = {}, {}
        durations = sorted({POLICY["warmup_s"] + POLICY["duration_s"][cell.scenario] for cell in cells})
        with av_inputs(cache, ROOT / "grader/stamp", durations, CLIP) as inputs:
            for seconds in durations:
                source = inputs / str(seconds)
                if len(Video(source / "video.y4m")) != seconds * FPS:
                    raise ValueError("incomplete stamped input")
                sources[seconds] = source

            def record(cell, seed, work):
                """Capture one run and return the input it played."""
                source = sources[POLICY["warmup_s"] + POLICY["duration_s"][cell.scenario]]
                print(cell.path / str(seed), flush=True)
                pins = capture(cell, seed, source, work, references=inputs, keep_failed=keep_failed,
                               diagnostic=diagnostic is not None)
                if versions.setdefault(cell.adapter, pins) != pins:
                    raise ValueError(f"changed versions for {cell.adapter}")
                return source

            measure_kwargs = {"diagnostic": diagnostic}
            contention_reruns = []
            measure_kwargs["contention_reruns"] = contention_reruns
            measure_kwargs["settle"] = lambda: wait_for_quiet(POLICY["min_idle_pct"])
            if "per_capture" in inspect.signature(measure).parameters:
                measure_kwargs["per_capture"] = step_options
            completed = measure(stage, jobs, lambda cell: cell.scenario == "clean", record,
                                ROOT / "grader/grade", ("--epoch", str(registry.SELECTED.number),
                                                         "--warmup", str(POLICY["warmup_s"])),
                                partial(accept, diagnostic=diagnostic is not None), **measure_kwargs)
        if not diagnostic:
            result = index(bundle, completed, contention_reruns)
            (bundle / "index.json").write_text(json.dumps(result, allow_nan=False, indent=2) + "\n")


def main():
    # Keep the long-standing `python3 -m runner OUTPUT` form while exposing
    # lightweight host setup commands without a quest installation.
    if len(sys.argv) > 1 and sys.argv[1] in {"doctor", "prefetch"}:
        command = sys.argv.pop(1)
        module = __import__(f"runner.{command}", fromlist=["main"])
        return module.main()
    parser = argparse.ArgumentParser(description=__doc__)
    registry.choose(parser)
    parser.add_argument("output", type=Path, nargs="?", default=Path(f"runs/{registry.SELECTED.number}/new-run"))
    parser.add_argument("--cache", type=Path)
    parser.add_argument("--adapter", action="append", choices=ROWS, help="diagnostic only, repeatable, omits index.json")
    parser.add_argument("--scenario", action="append", choices=sum(GROUPS.values(), ()),
                        help="also runs Clean, repeatable, omits index.json")
    parser.add_argument("--preset", choices=tuple(PRESETS), help="override non-Clean playout latency bounds (diagnostic)")
    parser.add_argument("--min-latency-ms", type=int, help="override playout floor in ms (diagnostic)")
    parser.add_argument("--max-latency-ms", type=int, help="override playout ceiling in ms (diagnostic)")
    parser.add_argument("--suite", choices=GROUPS, help="A/V scenario group, includes Clean (diagnostic)")
    parser.add_argument("--mode", choices=("sender", "receiver"), help="impaired role (diagnostic)")
    diagnostic_flags(parser, SEEDS)
    args = parser.parse_args()
    check_support()
    if args.cache is not None:
        args.cache = args.cache.expanduser()
    perceptual.prefetch(args.cache)
    args.output = args.output.absolute()
    run(**vars(args))


if __name__ == "__main__":
    raise SystemExit(main())
