"""Voice AI adapter runner with isolated impairment and atomic publication."""

from __future__ import annotations

import argparse
import json
import os
import signal
import subprocess
import tempfile
import threading
import tomllib
from threading import Event
from pathlib import Path

from grader.voice.score import grade
from ..host import exclusive, sample
from .bundle import REQUIRED, clean, fingerprint, index
from .contract import VoiceAdapter, verify_adapter
from .impairment import (ImpairmentBoundary, WireBytesSampler, linux_netem_command,
                         verify_impairment, write_impairment_report)
from .matrix import VOICE_ADAPTERS, VOICE_SEEDS, VoiceCell, scenario_policy, voice_matrix


def invoke_adapter(adapter: VoiceAdapter, cell: VoiceCell, seed: int, input_dir: Path, output_dir: Path,
                   impairment_endpoint: str, manifest: Path, events: Path, max_latency_ms: int,
                   host_log: Path, executable: Path | None = None) -> None:
    """Invoke one adapter through the uniform Voice CLI contract."""
    executable = executable or (Path(__file__).resolve().parents[2] / "adapters" / adapter.name / "run")
    if not executable.is_file() or not os.access(executable, os.X_OK):
        raise FileNotFoundError(executable)
    command = [str(executable), "--scenario", cell.profile, "--max-latency-ms", str(max_latency_ms),
               "--input-dir", str(input_dir), "--output-dir", str(output_dir),
               "--impairment-endpoint", impairment_endpoint, "--manifest-out", str(manifest),
               "--events-out", str(events)]
    with subprocess.Popen(command, start_new_session=True) as process:
        try:
            host_log.parent.mkdir(parents=True, exist_ok=True)
            with host_log.open("x") as stream:
                previous = None
                saturated = False
                while process.poll() is None:
                    current = sample()
                    if previous is not None and current["time_ns"] <= previous[0]:
                        raise ValueError("host monitor clock regressed")
                    stream.write(json.dumps(current) + "\n")
                    stream.flush()
                    if previous is not None:
                        idle = current["idle_s"] - previous[1]
                        busy = current["cpu_s"] - previous[2]
                        low = 100 * idle < 5 * (idle + busy)
                        if low and saturated:
                            raise ValueError("contended host: sustained CPU saturation")
                        saturated = low
                    previous = (current["time_ns"], current["idle_s"], current["cpu_s"])
                    try:
                        process.wait(timeout=1)
                    except subprocess.TimeoutExpired:
                        pass
            if process.returncode != 0:
                raise subprocess.CalledProcessError(process.returncode, command)
        finally:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass


def run_voice(output: Path, *, adapter: str | None = None, profile: str | None = None,
              max_latency_ms: int = 750, adapter_executable: Path | None = None) -> None:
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
            transport, codec, topology = VOICE_ADAPTERS[cell.adapter]
            row = VoiceAdapter(cell.adapter, transport, codec, topology)
            for seed in VOICE_SEEDS:
                cell_policy = scenario_policy(cell.profile)
                cell_latency_ms = int(cell_policy.get("max_latency_ms", max_latency_ms))
                work = stage / f"work-{cell.adapter}-{cell.profile}-{seed}"
                work.mkdir()
                evidence = work / "evidence"
                evidence.mkdir()
                (evidence / "profile.toml").write_text(cell.profile_text(seed))
                backend_report = stage / f"impairment-{cell.adapter}-{cell.profile}-{seed}.json"
                counter_file = stage / f"counter-{cell.adapter}-{cell.profile}-{seed}.txt"
                profile_data = tomllib.loads(cell.profile_text(seed))
                policy_direction = scenario_policy(cell.profile).get("direction", "up")
                boundary_manages_adapter = adapter_executable is not None
                if transport in ("quic", "webrtc-udp") and not boundary_manages_adapter:
                    # UDP rows are shaped by the pinned userspace backend. The
                    # adapter connects only to the announced 127.0.0.2 socket.
                    boundary = ImpairmentBoundary.moq_shaper(
                        evidence / "profile.toml", "127.0.0.1:9000", backend_report,
                        counter_file=counter_file)
                else:
                    caller_command = ()
                    agent_command = ()
                    if boundary_manages_adapter:
                        caller_command = (
                            str(adapter_executable), "--scenario", cell.profile,
                            "--max-latency-ms", str(cell_latency_ms), "--input-dir", str(input_dir),
                            "--output-dir", str(work), "--impairment-endpoint", "10.231.0.2:9000",
                            "--manifest-out", str(evidence / "adapter.json"),
                            "--events-out", str(work / "events.jsonl"),
                        )
                        if transport in ("quic", "webrtc-udp"):
                            # The injected caller is deliberately a test-only
                            # executable. Production UDP rows stay on shaper.
                            agent_command = ("python3", "-c", "import socket; s=socket.socket(socket.AF_INET,socket.SOCK_DGRAM); s.bind(('10.231.0.2',9000)); [(lambda x,a:s.sendto(x,a))(*s.recvfrom(65535)) for _ in range(4)]")
                        else:
                            agent_command = ("python3", "-c", "import socket; s=socket.socket(); s.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1); s.bind(('10.231.0.2',9000)); s.listen(1); c,_=s.accept(); [c.sendall(c.recv(1200)) for _ in range(4)]")
                    backend_command = linux_netem_command(
                        caller=f"caller-{seed}", agent=f"agent-{seed}",
                        veth_caller=f"veth-c-{seed}", veth_agent=f"veth-a-{seed}",
                        delay_ms=max(1, int(scenario_policy(cell.profile).get("rtt_ms", 20) / 2)),
                        rotate_ip=cell.profile == "nat-rebind",
                        rate_bps=profile_data.get(policy_direction, {}).get("rate", {}).get("bits_per_second"),
                        steps=tuple((float(step["at"].removesuffix("s")), int(step["bits_per_second"]))
                                   for step in profile_data.get(policy_direction, {}).get("steps", [])
                                   if "bits_per_second" in step),
                        report=str(backend_report), profile=cell.profile, seed=seed,
                        direction=policy_direction, counter_file=str(counter_file),
                        caller_command=caller_command, agent_command=agent_command)
                    boundary = ImpairmentBoundary.linux_netem(backend_command, "10.231.0.2:9000", backend_report)
                stop_sampling = Event()
                sampling_errors = []
                sampling = None
                failure = None
                try:
                    sampler = WireBytesSampler(
                        f"veth-c-{seed}" if transport not in ("quic", "webrtc-udp") else "veth-shaper",
                        work / "wire_bytes_series.jsonl",
                        read_counter=lambda _: tuple(int(value) for value in counter_file.read_text().split()),
                    )
                    def sample_wire_bytes():
                        try:
                            sampler.record(stop_sampling.is_set)
                        except BaseException as error:
                            sampling_errors.append(error)
                    sampling = threading.Thread(target=sample_wire_bytes, daemon=True)
                    sampling.start()
                    if not boundary_manages_adapter:
                        invoke_adapter(row, cell, seed, input_dir, work, boundary.endpoint, evidence / "adapter.json", work / "events.jsonl", cell_latency_ms, work / "host.jsonl", adapter_executable)
                    else:
                        boundary.process.wait()
                except BaseException as error:
                    failure = error
                    raise
                finally:
                    stop_sampling.set()
                    if sampling is not None:
                        sampling.join()
                    try:
                        boundary.close(require_report=True)
                    except BaseException:
                        if failure is None:
                            raise
                    if sampling_errors:
                        raise sampling_errors[0]
                if not backend_report.is_file():
                    raise ValueError("orchestrator impairment backend omitted its report")
                (work / "impairment.report.json").write_bytes(backend_report.read_bytes())
                verify_adapter(
                    evidence / "adapter.json", row, mode=cell.mode,
                    max_latency_ms=cell_latency_ms,
                    expected_remote=boundary.endpoint,
                    expected_interface=(f"veth-c-{seed}" if boundary_manages_adapter or transport not in ("quic", "webrtc-udp") else "veth-shaper"),
                )
                metadata_path = work / "metadata.json"
                if not metadata_path.is_file():
                    raise ValueError("Voice adapter must emit metadata.json with corpus asset IDs")
                metadata = json.loads(metadata_path.read_text())
                if not isinstance(metadata, dict) or metadata.get("scenario") != cell_policy.get("kind", cell.profile) or not metadata.get("uplink_asset_id"):
                    raise ValueError("invalid Voice capture metadata")
                report_path = work / "impairment.report.json"
                if not report_path.exists():
                    raise ValueError("adapter did not emit impairment.report.json")
                manifest = json.loads((evidence / "adapter.json").read_text())
                direction = scenario_policy(cell.profile).get("direction", "up")
                verified = verify_impairment(report_path, direction=direction,
                                             encoded_bytes=manifest["encoded_bytes"][direction],
                                             profile=cell.profile, seed=seed,
                                             require_rebind=cell.profile == "nat-rebind")
                # Publish the common, validated report while retaining the raw
                # backend counters under its `raw` member.
                write_impairment_report(report_path, verified)
                destination = bundle / cell.path / str(seed)
                destination.parent.mkdir(parents=True, exist_ok=True)
                grade(input_dir, work, destination)
                if cell.profile == "clean":
                    clean(json.loads((destination / "report.json").read_text()))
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
