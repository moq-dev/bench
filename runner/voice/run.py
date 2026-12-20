"""Voice AI adapter runner with isolated impairment and atomic publication."""

from __future__ import annotations

import argparse
import json
import os
import signal
import subprocess
import tempfile
from pathlib import Path

from grader.voice.score import grade
from ..host import exclusive, monitor
from .bundle import REQUIRED, clean, fingerprint, index
from .contract import VoiceAdapter, verify_adapter
from .impairment import verify_impairment
from .matrix import VOICE_ADAPTERS, VOICE_SEEDS, VoiceCell, voice_matrix


def invoke_adapter(adapter: VoiceAdapter, cell: VoiceCell, seed: int, input_dir: Path, output_dir: Path,
                   impairment_endpoint: str, manifest: Path, events: Path, max_latency_ms: int) -> None:
    """Invoke one adapter through the uniform Voice CLI contract."""
    executable = Path(__file__).resolve().parents[2] / "adapters" / adapter.name / "run"
    if not executable.is_file() or not os.access(executable, os.X_OK):
        raise FileNotFoundError(executable)
    command = [str(executable), "--scenario", cell.profile, "--max-latency-ms", str(max_latency_ms),
               "--input-dir", str(input_dir), "--output-dir", str(output_dir),
               "--impairment-endpoint", impairment_endpoint, "--manifest-out", str(manifest),
               "--events-out", str(events)]
    with subprocess.Popen(command, start_new_session=True) as process:
        try:
            if process.wait() != 0:
                raise subprocess.CalledProcessError(process.returncode, command)
        finally:
            if process.poll() is None:
                try:
                    os.killpg(process.pid, signal.SIGTERM)
                except ProcessLookupError:
                    pass


def run_voice(output: Path, *, adapter: str | None = None, profile: str | None = None,
              max_latency_ms: int = 750) -> None:
    """Run clean plus selected Voice profiles and atomically publish a full matrix."""
    if output.exists():
        raise FileExistsError(output)
    cells = [cell for cell in voice_matrix() if (adapter is None or cell.adapter == adapter)
             and (profile is None or cell.profile in ("clean", profile))]
    if not cells:
        raise ValueError("empty Voice matrix")
    output.parent.mkdir(parents=True, exist_ok=True)
    with exclusive(), tempfile.TemporaryDirectory(dir=output.parent) as directory:
        stage, bundle = Path(directory), Path(directory) / "bundle"
        input_dir = stage / "voice-input"
        subprocess.run([str(Path(__file__).resolve().parents[2] / "grader/voice-stamp"), str(input_dir), "--voice"], check=True)
        completed = {}
        for cell in cells:
            row = VoiceAdapter(cell.adapter, "websocket", cell.codec)
            for seed in VOICE_SEEDS:
                work = stage / f"work-{cell.adapter}-{cell.profile}-{seed}"
                work.mkdir()
                evidence = work / "evidence"
                evidence.mkdir()
                (evidence / "profile.toml").write_text(cell.profile_text(seed))
                invoke_adapter(row, cell, seed, input_dir, work, "127.0.0.2:0", evidence / "adapter.json", work / "events.jsonl", max_latency_ms)
                verify_adapter(evidence / "adapter.json", row, mode=cell.mode, max_latency_ms=max_latency_ms)
                report_path = work / "impairment.report.json"
                if not report_path.exists():
                    raise ValueError("adapter did not emit impairment.report.json")
                manifest = json.loads((evidence / "adapter.json").read_text())
                verify_impairment(report_path, direction="up", encoded_bytes=manifest["encoded_bytes"]["up"],
                                  profile=cell.profile, seed=seed, require_rebind=cell.profile == "nat-rebind")
                destination = bundle / cell.path / str(seed)
                destination.mkdir(parents=True)
                grade(input_dir, work, destination)
                for name in REQUIRED:
                    if name in ("profile.toml", "adapter.json"):
                        continue
                    source = work / name if (work / name).exists() else evidence / name
                    if source.is_file():
                        source.rename(destination / name)
                (destination / "profile.toml").write_text((evidence / "profile.toml").read_text())
                (destination / "adapter.json").write_text((evidence / "adapter.json").read_text())
                completed[cell, seed] = fingerprint(destination)
        if adapter is None and profile is None:
            (bundle / "index.json").write_text(json.dumps(index(bundle, completed), indent=2) + "\n")
        bundle.rename(output)

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--adapter", choices=tuple(VOICE_ADAPTERS))
    parser.add_argument("--profile")
    parser.add_argument("--max-latency-ms", type=int, default=750)
    args = parser.parse_args()
    run_voice(args.output, adapter=args.adapter, profile=args.profile, max_latency_ms=args.max_latency_ms)
