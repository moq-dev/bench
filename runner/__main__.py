"""Run the entire epoch, or collect non-publishable evidence for one adapter."""

import argparse
import json
import os
import subprocess
import tempfile
from pathlib import Path

from grader.grade import grade
from grader.y4m import FPS, Video
from .bundle import TRANSPORT, clean, fingerprint, index, metrics, native_resolution
from .host import Recorder, exclusive
from .matrix import GROUPS, POLICY, ROOT, ROWS, SEEDS, matrix
from .transport import capture


def run(output: Path, adapter=None, scenario=None):
    """Start with an empty staging directory. A failed run cannot be resumed."""
    if output.exists():
        raise FileExistsError(output)
    cells = [cell for cell in matrix() if (not adapter or cell.adapter == adapter)
             and (not scenario or cell.scenario in ("clean", scenario))]
    if not cells:
        raise ValueError("empty matrix")
    for name in {cell.adapter for cell in cells}:
        executable = ROOT / "adapters" / name / "run"
        if not executable.is_file() or not os.access(executable, os.X_OK):
            raise FileNotFoundError(executable)

    output.parent.mkdir(parents=True, exist_ok=True)
    with exclusive(), tempfile.TemporaryDirectory(dir=output.parent) as directory:
        stage = Path(directory)
        bundle = stage / "bundle"
        completed, versions = {}, {}
        recorder = Recorder(POLICY["min_idle_pct"])
        for cell in cells:
            seconds = POLICY["warmup_s"] + POLICY["duration_s"][cell.scenario]
            source = stage / f"source-{seconds}"
            if not source.exists():
                subprocess.run([ROOT / "grader/stamp", source, "--duration", str(seconds)], check=True)
                if len(Video(source / "video.y4m")) != seconds * FPS:
                    raise ValueError("incomplete stamped input")
                for file in source.iterdir():
                    file.chmod(0o444)
            for seed in SEEDS:
                destination = bundle / cell.path / str(seed)
                print(destination.relative_to(bundle), flush=True)
                with tempfile.TemporaryDirectory(dir=stage) as tmp:
                    work, pins, attempts = recorder.record(
                        Path(tmp), source, lambda work: capture(cell, seed, source, work))
                    if versions.setdefault(cell.adapter, pins) != pins:
                        raise ValueError(f"changed versions for {cell.adapter}")
                    grade(source, work, destination, warmup_s=POLICY["warmup_s"])
                    for name in TRANSPORT:
                        (work / "evidence" / name).rename(destination / name)
                    (destination / "attempts.json").write_text(json.dumps(attempts) + "\n")
                    report = json.loads((destination / "report.json").read_text())
                    values = metrics(report)
                    row = ROWS[cell.adapter]
                    manifest = json.loads((destination / "adapter.json").read_text())
                    if "decoded_sizes" in manifest or (
                        row.transport == "webrtc-udp" and "chromium" in row.components
                    ):
                        timestamps = json.loads((work / "timestamps.json").read_text())
                        native_resolution(timestamps, manifest.get("decoded_sizes"))
                    if cell.scenario == "clean":
                        clean(report, values)
                    completed[cell, seed] = fingerprint(destination)
        if adapter is None and scenario is None:
            result = index(bundle, completed)
            (bundle / "index.json").write_text(json.dumps(result, allow_nan=False, indent=2) + "\n")
        bundle.rename(output)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--adapter", choices=ROWS, help="diagnostic only, omits index.json")
    parser.add_argument("--scenario", choices=sum(GROUPS.values(), ()), help="also runs Clean, omits index.json")
    args = parser.parse_args()
    run(args.output.resolve(), args.adapter, args.scenario)


if __name__ == "__main__":
    main()
