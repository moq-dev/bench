"""Voice AI adapter runner with isolated impairment and atomic publication."""

import argparse
import json
import os
import signal
import subprocess
import sys
import tempfile
from pathlib import Path

from grader.audio import RATE, read_wav
from grader.stamp import VOICE_ROLES, stamp_voice_from_cache
from grader.voice.score import grade
from ..host import exclusive, sample
from .bundle import clean, fingerprint, index
from .contract import VoiceAdapter, merge_roles, verify_adapter, verify_synthesis
from .impairment import verify_impairment, write_impairment_report
from .matrix import AEC, AEC_KEYS, POLICY, ROOT, TTS_SPEED, VOICE_ADAPTERS, VOICE_DEFAULT_LATENCY_MS, VOICE_SEEDS, latency_budget, scenario_policy, voice_matrix, voice_profiles


def executable(name):
    """Resolve a matrix row to the executable shared by its two endpoints."""
    directory = {
        "ws-opus": "websocket-tcp", "ws-pcm16": "websocket-tcp",
        "moq-native-direct": "moq-native", "moq-native-relay": "moq-native",
        "moq-js-direct": "moq-js", "moq-js-relay": "moq-js",
        "webrtc-chrome-default": "webrtc-chrome", "webrtc-chrome-tuned": "webrtc-chrome",
        "webrtc-livekit-sfu": "webrtc-livekit", "webrtc-pion-p2p": "webrtc-pion",
    }[name]
    return ROOT / "adapters" / f"voice-{directory}" / "run"


def capture(row, latency, source, work):
    program = executable(row.name)
    if not program.is_file() or not os.access(program, os.X_OK):
        raise FileNotFoundError(program)
    # A private PID namespace reaps the entire endpoint tree on setup failure. Its own /proc keeps
    # Chromium's crash handler from hanging 5 s on PIDs it cannot find.
    command = ["unshare", "-Urmn", "--pid", "--fork", "--kill-child", "--mount-proc", sys.executable,
               "-m", "runner.voice.network", program, row.name, str(latency), source, work]
    host_log = work / "host.jsonl"
    before = {f: f.stat().st_ctime_ns for f in source.rglob("*")}
    with subprocess.Popen(command, start_new_session=True) as process:
        try:
            with host_log.open("x") as stream:
                previous = None
                saturated = False
                while True:
                    current = sample()
                    if previous is not None and current["time_ns"] <= previous[0]:
                        raise ValueError("host monitor clock regressed")
                    stream.write(json.dumps(current) + "\n")
                    stream.flush()
                    if previous is not None and current["time_ns"] - previous[0] >= 1_000_000_000:
                        idle = current["idle_s"] - previous[1]
                        busy = current["cpu_s"] - previous[2]
                        low = 100 * idle < POLICY["min_idle_pct"] * (idle + busy)
                        if low and saturated:
                            raise ValueError("contended host: sustained CPU saturation")
                        saturated = low
                    if process.poll() is not None:
                        break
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
    if before != {f: f.stat().st_ctime_ns for f in source.rglob("*")}:
        raise ValueError("adapter changed the Voice reference")


def _validate_role_assets(work: Path) -> None:
    """Require both endpoint roles to report the pinned corpus assets."""
    for role in ("caller", "agent"):
        metadata = json.loads((work / f"{role}.metadata.json").read_text())
        for key in ("uplink_asset_id", "downlink_asset_id"):
            if metadata.get(key) != POLICY[key]:
                raise ValueError(f"{role} metadata {key} does not match the epoch policy")


def run_voice(output: Path, *, adapter: str | None = None, profile: str | None = None,
              max_latency_ms: int = VOICE_DEFAULT_LATENCY_MS) -> None:
    """Run Clean first and atomically publish only a complete matrix."""
    output = output.absolute()
    if output.exists():
        raise FileExistsError(output)
    if adapter is None and profile is None and max_latency_ms != VOICE_DEFAULT_LATENCY_MS:
        raise ValueError("full Voice publication uses the epoch default max latency")
    if profile is not None:
        scenario_policy(profile)
    cells = [cell for cell in voice_matrix() if adapter is None or cell.adapter == adapter]
    if profile is not None:
        rows = {cell.adapter for cell in cells if cell.profile == profile}
        cells = [cell for cell in cells if cell.adapter in rows and cell.profile in ("clean", profile)]
    if not cells:
        raise ValueError(f"no Voice cell for adapter={adapter} profile={profile}")
    output.parent.mkdir(parents=True, exist_ok=True)
    with exclusive(), tempfile.TemporaryDirectory(dir=output.parent) as directory:
        stage = Path(directory)
        source, bundle = stage / "voice-input", stage / "bundle"
        stamp_voice_from_cache(Path.home() / ".cache/moq-bench", source)
        reply_ms = len(read_wav(source / VOICE_ROLES[POLICY["downlink_asset_id"]][1])) * 1000 / RATE
        completed = {}
        for cell in cells:
            row = VoiceAdapter(cell.adapter, *VOICE_ADAPTERS[cell.adapter])
            policy = scenario_policy(cell.profile)
            direction = policy["direction"]
            latency = latency_budget(policy, max_latency_ms)
            for seed in VOICE_SEEDS:
                work = stage / "captures" / cell.path / str(seed)
                work.mkdir(parents=True)
                profile_path = work / "profile.toml"
                profile_path.write_text(cell.profile_text(seed))
                capture(row, latency, source, work)
                if profile_path.read_text() != cell.profile_text(seed):
                    raise ValueError("changed Voice impairment profile")
                backend = work / "backend.json"
                report = json.loads(backend.read_text())
                if report["backend"] != "linux-netem":
                    raise ValueError("unexpected Voice impairment backend")
                merge_roles(work, report["target"])
                _validate_role_assets(work)
                verify_synthesis(work, transport=row.transport, reply_ms=reply_ms, speed=TTS_SPEED)
                metadata_path = work / "metadata.json"
                metadata = json.loads(metadata_path.read_text())
                for key in ("uplink_asset_id", "downlink_asset_id"):
                    expected_asset = POLICY[key]
                    if metadata.get(key) != expected_asset:
                        raise ValueError(f"Voice metadata {key} does not match the epoch policy")
                if policy["kind"] == "aec":
                    expected_aec = {key: AEC[key] for key in AEC_KEYS}
                    if any(metadata.get(key) != value for key, value in expected_aec.items()):
                        raise ValueError("AEC metadata does not match the epoch policy")
                    metadata.update(expected_aec)
                    metadata_path.write_text(json.dumps(metadata))
                if policy["kind"] == "nat-rebind":
                    observed = report.get("rebind_ms")
                    if type(observed) not in (int, float) or observed < 0:
                        raise ValueError("missing observed NAT rebind timing")
                    # Adapter metadata is untrusted. The supervisor's measured
                    # transition is the sole timestamp used by the grader.
                    metadata.pop("rebind_ms", None)
                    metadata.pop("ip_rebind_ms", None)
                    metadata.update(rebind_ms=observed, ip_rebind_ms=observed)
                    metadata["rebind_window_ms"] = 500
                    metadata_path.write_text(json.dumps(metadata))
                manifest = verify_adapter(
                    work / "adapter.json", row, mode=cell.mode, max_latency_ms=latency,
                    expected_remote=report["endpoint"], expected_interface="veth-c")
                verified = verify_impairment(
                    backend, direction=direction, encoded_bytes=manifest.encoded_bytes[direction],
                    profile=cell.profile, seed=seed, require_rebind=cell.profile == "nat-rebind",
                    require_live_reply=policy["kind"] == "downlink-blackout")
                write_impairment_report(work / "impairment.report.json", verified)
                metadata = json.loads(metadata_path.read_text())
                if metadata.get("scenario") != cell.profile or metadata.get("scenario_kind") != policy["kind"] or not metadata.get("uplink_asset_id"):
                    raise ValueError("invalid Voice capture metadata")
                if policy["kind"] == "downlink-blackout":
                    for name in ("downlink.wav", "downlink_timestamps.json"):
                        if not (work / name).is_file():
                            raise ValueError(f"{cell.profile} requires {name}")
                destination = bundle / cell.path / str(seed)
                grade(source, work, destination)
                if policy["kind"] == "downlink-blackout":
                    graded = json.loads((destination / "report.json").read_text())
                    if not isinstance(graded.get("downlink"), dict):
                        raise ValueError(f"{cell.profile} grading omitted downlink evidence")
                if cell.profile == "clean":
                    clean(json.loads((destination / "report.json").read_text()))
                for name in ("profile.toml", "adapter.json", "backend.json", "host.jsonl",
                             "wire_bytes_series.jsonl", "impairment.report.json"):
                    (work / name).rename(destination / name)
                completed[cell, seed] = fingerprint(destination)
        if adapter is None and profile is None:
            (bundle / "index.json").write_text(json.dumps(index(bundle, completed), indent=2) + "\n")
        bundle.rename(output)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--adapter", choices=tuple(VOICE_ADAPTERS))
    parser.add_argument("--profile", choices=voice_profiles())
    parser.add_argument("--max-latency-ms", type=int, default=VOICE_DEFAULT_LATENCY_MS)
    args = parser.parse_args()
    run_voice(args.output.resolve(), adapter=args.adapter, profile=args.profile, max_latency_ms=args.max_latency_ms)
