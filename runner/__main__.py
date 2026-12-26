"""Run the entire epoch, or collect non-publishable evidence for one adapter."""

import argparse
import json
import os
import subprocess
from dataclasses import replace
from itertools import product
from pathlib import Path

from grader import perceptual
from grader.y4m import FPS, Video
from .batch import measure
from .build import build
from .bundle import TRANSPORT, clean, fingerprint, index, metrics, native_resolution, staged
from .host import exclusive
from .matrix import GROUPS, POLICY, PRESETS, ROOT, ROWS, SEEDS, matrix
from .transport import capture


def step_options(cell, work):
    """Give each grader the applied media-link steps on the same clock as the frames."""
    if not cell.dynamic:
        return ()
    report = json.loads((work / "evidence/impairment.report.json").read_text())
    drop, recovery = (step["applied_ms"] - report["origin_ms"] for step in report["steps"]
                      if step["direction"] == cell.direction)
    return "--drop-ms", str(drop), "--recovery-ms", str(recovery)


def accept(cell, work: Path, destination: Path):
    """Move a graded capture's evidence beside its scores, and gate them."""
    for name in TRANSPORT:
        (work / "evidence" / name).rename(destination / name)
    report = json.loads((destination / "report.json").read_text())
    values = metrics(report, cell.dynamic)
    row = ROWS[cell.adapter]
    manifest = json.loads((destination / "adapter.json").read_text())
    if "decoded_sizes" in manifest or (row.transport == "webrtc-udp" and "chromium" in row.components):
        timestamps = json.loads((work / "timestamps.json").read_text())
        native_resolution(timestamps, manifest.get("decoded_sizes"))
    if cell.scenario == "clean":
        clean(report, values)
    return fingerprint(destination)


def run(output: Path, adapter=None, scenario=None, preset=None, min_latency_ms=None, max_latency_ms=None):
    """Start with an empty staging directory. A failed run cannot be resumed."""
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
    cells = [cell for cell in matrix() if not adapter or cell.adapter == adapter]
    if scenario is not None:
        rows = {cell.adapter for cell in cells if cell.scenario == scenario}
        cells = [cell for cell in cells if cell.adapter in rows and cell.scenario in ("clean", scenario)]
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

    with exclusive(), staged(output) as stage:
        build(ROOT / "adapters" / cell.adapter / "run" for cell in cells)
        bundle = stage / "bundle"
        versions, sources = {}, {}
        durations = sorted({POLICY["warmup_s"] + POLICY["duration_s"][cell.scenario] for cell in cells})
        subprocess.run([ROOT / "grader/stamp", stage / "source", "--durations", *map(str, durations)], check=True)
        for seconds in durations:
            source = stage / "source" / str(seconds)
            if len(Video(source / "video.y4m")) != seconds * FPS:
                raise ValueError("incomplete stamped input")
            for file in source.iterdir():
                file.chmod(0o444)
            sources[seconds] = source

        def record(cell, seed, work):
            """Capture one run and return the input it played."""
            source = sources[POLICY["warmup_s"] + POLICY["duration_s"][cell.scenario]]
            print(cell.path / str(seed), flush=True)
            pins = capture(cell, seed, source, work)
            if versions.setdefault(cell.adapter, pins) != pins:
                raise ValueError(f"changed versions for {cell.adapter}")
            return source

        completed = measure(stage, product(cells, SEEDS), lambda cell: cell.scenario == "clean", record,
                            ROOT / "grader/grade", ("--warmup", str(POLICY["warmup_s"])), accept, per_capture=step_options)
        if adapter is None and scenario is None and not custom_latency:
            result = index(bundle, completed)
            (bundle / "index.json").write_text(json.dumps(result, allow_nan=False, indent=2) + "\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--adapter", choices=ROWS, help="diagnostic only, omits index.json")
    parser.add_argument("--scenario", choices=sum(GROUPS.values(), ()), help="also runs Clean, omits index.json")
    parser.add_argument("--preset", choices=tuple(PRESETS), help="override non-Clean playout latency bounds (diagnostic)")
    parser.add_argument("--min-latency-ms", type=int, help="override playout floor in ms (diagnostic)")
    parser.add_argument("--max-latency-ms", type=int, help="override playout ceiling in ms (diagnostic)")
    args = parser.parse_args()
    perceptual.prefetch()
    run(args.output.resolve(), args.adapter, args.scenario, args.preset, args.min_latency_ms, args.max_latency_ms)


if __name__ == "__main__":
    main()
