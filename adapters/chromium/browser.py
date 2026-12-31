"""Run Chromium as one role of an A/V call, per the runner contract. Each row adds only its topology."""

import argparse
import json
import struct
import subprocess
import time
import wave
from contextlib import nullcontext
from pathlib import Path

from . import y4m

RATE = 48_000


def parse(description):
    """Read the runner's contract, and whether this role sends the media."""
    parser = argparse.ArgumentParser(description=description)
    parser.add_argument("--role", choices=("impaired", "peer"), required=True)
    parser.add_argument("--mode", choices=("sender", "receiver"), required=True)
    for name in ("local-ip", "peer-ip"):
        parser.add_argument(f"--{name}", required=True)
    for name in ("control-dir", "manifest-out"):
        parser.add_argument(f"--{name}", type=Path, required=True)
    for name in ("input-video", "input-audio", "output-video", "output-audio", "timestamps-out"):
        parser.add_argument(f"--{name}", type=Path)
    parser.add_argument("--min-latency-ms", type=int)
    parser.add_argument("--max-latency-ms", type=int)
    parser.add_argument("--transport", default="webtransport")
    args = parser.parse_args()
    for name in ("min_latency_ms", "max_latency_ms"):
        value = getattr(args, name)
        if value is not None and (value < 0 or value > 10_000):
            parser.error(f"{name} must be from 0 through 10000")
    if (args.min_latency_ms is not None and args.max_latency_ms is not None
            and args.min_latency_ms > args.max_latency_ms):
        parser.error("min_latency_ms must not exceed max_latency_ms")
    # The runner hands the media files to the role that sends or receives them.
    args.sending = (args.role == "impaired") == (args.mode == "sender")
    inputs = args.input_video, args.input_audio
    outputs = args.output_video, args.output_audio, args.timestamps_out
    if not all(inputs if args.sending else outputs) or any(outputs if args.sending else inputs):
        parser.error("wrong media paths for this role")
    return args


def browse(args, script, work, **options):
    """Run this role's browser to completion. Return what it observed, and decoded_sizes if it received."""
    config = {key: str(value) if isinstance(value, Path) else value for key, value in vars(args).items()}
    config |= dict(result=str(work / "result.json"), **options)
    if args.sending:
        with wave.open(str(args.input_audio)) as wav:
            if wav.getparams()[:3] != (1, 2, RATE):
                raise ValueError("expected stamped mono 48 kHz PCM16")
            pcm = wav.readframes(wav.getnframes())
            if len(pcm) != wav.getnframes() * 2:
                raise ValueError("short WAV")
        (work / "source.pcm").write_bytes(pcm)
        config["input_pcm"] = str(work / "source.pcm")
    else:
        config["output_pcm"] = str(work / "pcm")
    sizes, decoded = [], None
    with (args.output_video.open("w+b") if args.output_video else nullcontext() as capture,
          subprocess.Popen(["node", script], stdin=subprocess.PIPE, stdout=subprocess.PIPE) as driver):
        try:
            driver.stdin.write(json.dumps(config).encode())
            driver.stdin.close()
            while header := driver.stdout.read(4):
                if len(header) != 4:
                    break
                length, = struct.unpack("<I", header)
                frame = driver.stdout.read(length)
                if len(frame) != length:
                    break
                sizes.append(y4m.append(capture, frame))
            if driver.wait():
                raise subprocess.CalledProcessError(driver.returncode, driver.args)
        finally:
            driver.kill()
        if capture:
            decoded = y4m.finish(capture, sizes)
    return json.loads((work / "result.json").read_text()), decoded


def save(args, work, log, rate=RATE):
    """Write the captured sound and its timestamps at 48 kHz."""
    pcm = work / "pcm"
    if rate != RATE:
        # A pipe keeps FFmpeg's duration guesses out of the sample count.
        data = subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "s16le", "-ar", str(rate), "-ac", "1", "-i", pcm,
                               "-ar", str(RATE), "-f", "s16le", "-"], check=True, stdout=subprocess.PIPE).stdout
        log = log | {"audio": [block | {"sample": round(block["sample"] * RATE / rate)} for block in log["audio"]]}
    else:
        data = pcm.read_bytes()
    with wave.open(str(args.output_audio), "wb") as out:
        out.setparams((1, 2, RATE, 0, "NONE", ""))
        out.writeframes(data)
    args.timestamps_out.write_text(json.dumps(log))


def leave(args, manifest):
    """Write the manifest, and hold both roles until the receiver has written its media.

    The runner limits how long one role may outlive the other, and rescaling a long capture is slow.
    """
    args.manifest_out.write_text(json.dumps(manifest, indent=2))
    written = args.control_dir / "written"
    if not args.sending:
        written.touch()
    while not written.exists():
        time.sleep(0.01)


def webrtc(args, script, work, topology, *, local=None, remote=None, **options):
    """Run one Chromium WebRTC peer. Return its manifest, once its ICE pair is the veth's, or uses the addresses given."""
    observed, decoded = browse(args, script, work, **options)
    manifest = observed["manifest"] | {"mode": args.mode, "topology": topology}
    manifest["versions"] = {"chromium": observed["chromium"], **manifest.get("versions", {})}
    for end, allowed in (("local", local or [args.local_ip]), ("remote", remote or [args.peer_ip])):
        if manifest["ice_pair"][end].rpartition(":")[0] not in allowed:
            raise ValueError(f"unexpected ICE route {manifest['ice_pair']}")
    if not args.sending:
        save(args, work, observed["timestamps"])
        manifest["decoded_sizes"] = decoded
    return manifest
