"""UDP routing, adapter execution and evidence checked before grading."""

import json
import os
import re
import signal
import select
import time
import subprocess
from contextlib import contextmanager
from pathlib import Path

from . import simulcast
from .host import monitor
from .matrix import MOQ_REV, ROOT, ROWS, Cell

LISTEN = "127.0.0.2"
PEER = "127.0.0.1"
PIN = re.compile(r"(?:v?\d+(?:\.\d+){2,3}(?:[-+][\w.+-]+)?|[0-9a-f]{40})")


def verify(cell: Cell, seed: int, listen: str, evidence: Path):
    """Cross-check the negotiated path and media counters with the live shaper."""
    if (evidence / "profile.toml").read_bytes() != cell.profile(seed).encode():
        raise ValueError("changed shaper profile")
    manifest = json.loads((evidence / "adapter.json").read_text())
    row = ROWS[cell.adapter]
    expected = dict(adapter=cell.adapter, mode=cell.mode, transport=row.transport,
                    topology=row.topology, video_codec="h264", audio_codec="opus")
    for key, value in expected.items():
        if manifest.get(key) != value:
            raise ValueError(f"expected {key}={value}")
    for key in ("encoder", "decoder"):
        name = manifest.get(key)
        if not isinstance(name, str) or name.strip().lower() in ("", "unknown", "n/a"):
            raise ValueError(f"missing {key} backend")
    versions = manifest.get("versions")
    for component in row.components:
        pin = versions.get(component) if isinstance(versions, dict) else None
        if not isinstance(pin, str) or not PIN.fullmatch(pin):
            raise ValueError(f"missing pin for {component}")
        if component in ("moq", "moq-relay") and pin != MOQ_REV:
            raise ValueError(f"wrong {component} revision")
    simulcast.verify(cell, manifest)

    hop = manifest.get("ice_pair" if row.transport == "webrtc-udp" else "hop")
    if not isinstance(hop, dict) or hop.get("remote") != listen:
        raise ValueError("selected peer bypassed shaper")
    if row.transport != "webtransport" or "local" in hop:
        peer(hop.get("local"))

    report = json.loads((evidence / "shaper.report.json").read_text())
    name = "near-zero" if cell.scenario == "clean" else cell.scenario
    if report.get("profile") != name or type(report.get("seed")) is not int or report["seed"] != seed:
        raise ValueError("wrong shaper profile or seed")
    for direction in ("up", "down"):
        count = report.get(direction, {}).get("bytes")
        if type(count) is not int or count <= 0:
            raise ValueError(f"missing shaper traffic on {direction}")
    encoded = manifest.get("encoded_bytes", {}).get(cell.direction)
    if type(encoded) is not int or encoded <= 0 or 2 * report[cell.direction]["bytes"] < encoded:
        raise ValueError(f"invalid or bypassed {cell.direction} media")
    return versions


@contextmanager
def shape(cell: Cell, seed: int, evidence: Path, target: str):
    """Wait for the bind announcement, then require the exit-time verify verdict."""
    profile = evidence / "profile.toml"
    profile.write_text(cell.profile(seed))
    command = ["moq-shaper", "--profile", profile, "--listen", f"{LISTEN}:0",
               "--target", target, "--report", evidence / "shaper.report.json"]
    with subprocess.Popen(command, stdout=subprocess.PIPE, text=True) as proc:
        try:
            name = "near-zero" if cell.scenario == "clean" else cell.scenario
            ready = proc.stdout.readline().strip()
            match = re.fullmatch(rf"shaper: ({re.escape(LISTEN)}:\d+) -> " + re.escape(target)
                                 + f", seed {seed}, profile {name}", ready)
            if not match:
                raise ValueError(f"shaper failed to start: {ready}")
            yield proc, match[1]
        finally:
            proc.terminate()
            proc.wait()
        if proc.returncode:
            raise subprocess.CalledProcessError(proc.returncode, command)


def peer(address):
    """Accept only a bound IPv4 loopback endpoint, distinct from the shaper IP."""
    host, _, port = str(address).partition(":")
    if host != PEER or not port.isascii() or not port.isdecimal() or not 0 < int(port) <= 65535:
        raise ValueError("expected bound loopback peer")
    return address


def read_target(stream):
    """Bound the whole startup line by MoQ audio-quality's 20 s startup window."""
    deadline = time.monotonic() + 20
    line = bytearray()
    while len(line) <= len("127.0.0.1:65535"):
        remaining = deadline - time.monotonic()
        if remaining <= 0 or not select.select([stream], [], [], remaining)[0]:
            raise TimeoutError("adapter did not bind its target")
        byte = os.read(stream.fileno(), 1)
        if byte == b"\n":
            return peer(line.decode("ascii"))
        if not byte:
            break
        line.extend(byte)
    raise ValueError("missing or malformed adapter target")


def capture(cell: Cell, seed: int, source: Path, work: Path):
    """Measure a fresh adapter process and return its validated version pins."""
    evidence = work / "evidence"
    evidence.mkdir()
    # Never grade against a reference that changed during capture.
    before = {file: file.stat().st_ctime_ns for file in source.iterdir()}
    command = [
        ROOT / "adapters" / cell.adapter / "run", "--mode", cell.mode,
        "--input-video", source / "video.y4m", "--input-audio", source / "audio.wav",
        "--output-video", work / "video.y4m", "--output-audio", work / "audio.wav",
        "--shaper-addr", "-", "--manifest-out", evidence / "adapter.json",
        "--timestamps-out", work / "timestamps.json",
    ]
    with subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, start_new_session=True) as adapter:
        try:
            with adapter.stdout:
                target = read_target(adapter.stdout)
            with shape(cell, seed, evidence, target) as (shaper, listen):
                adapter.stdin.write(f"{listen}\n".encode())
                adapter.stdin.close()
                monitor(adapter, shaper, evidence / "host.jsonl")
        finally:
            # Also reap siblings such as a relay if startup or capture failed.
            try:
                os.killpg(adapter.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
    if before != {file: file.stat().st_ctime_ns for file in source.iterdir()}:
        raise ValueError("adapter changed the stamped reference")
    return verify(cell, seed, listen, evidence)
