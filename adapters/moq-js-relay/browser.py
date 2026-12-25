"""Run Chromium as one role of a MoQ call, for every row with a browser end."""

import argparse
import json
import struct
import subprocess
import sys
import time
import wave
from contextlib import nullcontext
from pathlib import Path

from evidence import encoded, estimates

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
from chromium import y4m  # noqa: E402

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
    args = parser.parse_args()
    # The runner hands the media files to the role that sends or receives them.
    args.sending = (args.role == "impaired") == (args.mode == "sender")
    inputs = args.input_video, args.input_audio
    outputs = args.output_video, args.output_audio, args.timestamps_out
    if not all(inputs if args.sending else outputs) or any(outputs if args.sending else inputs):
        parser.error("wrong media paths for this role")
    return args


def browse(args, host, server, work, ladder):
    """Run this role's browser to completion. Return what it observed, and decoded_sizes if it received."""
    config = {key: str(value) for key, value in vars(args).items() if value is not None and key not in ("min_latency_ms", "max_latency_ms")}
    config |= dict(
        endpoint=f"{host}:{server['port']}", pin=server["pin"], result=str(work / "result.json"), ladder=ladder,
        min_latency_ms=args.min_latency_ms, max_latency_ms=args.max_latency_ms,
    )
    if args.input_audio:
        with wave.open(str(args.input_audio)) as wav:
            if wav.getparams()[:3] != (1, 2, RATE):
                raise ValueError("expected mono 48 kHz PCM16")
            (work / "source.pcm").write_bytes(wav.readframes(wav.getnframes()))
        config["input_pcm"] = str(work / "source.pcm")
    else:
        config["output_pcm"] = str(work / "pcm")
    sizes, decoded = [], None
    with (args.output_video.open("w+b") if args.output_video else nullcontext() as capture,
          subprocess.Popen(["node", HERE / "driver.mjs"], stdin=subprocess.PIPE, stdout=subprocess.PIPE) as driver):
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
        if args.output_video:
            decoded = y4m.finish(capture, sizes)
    return json.loads((work / "result.json").read_text()), decoded


def sent(args, observed):
    """Describe the publisher's encoders."""
    reports = observed["reports"]
    manifest = {"encoder": observed["encoder"], "estimates": estimates(reports), "publisher_reports": reports}
    return manifest | ({"encoded_bytes": {"up": encoded(reports[-1])}} if args.mode == "sender" else {})


def received(args, observed, decoded, work):
    """Write the capture and describe the subscriber."""
    # The player renders at the speaker's rate. A pipe keeps FFmpeg's duration guesses out of the sample count.
    rate, log = observed["sampleRate"], observed["timestamps"]
    pcm = subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "s16le", "-ar", str(rate), "-ac", "1", "-i", work / "pcm",
                          "-ar", str(RATE), "-f", "s16le", "-"], check=True, stdout=subprocess.PIPE).stdout
    with wave.open(str(args.output_audio), "wb") as out:
        out.setparams((1, 2, RATE, 0, "NONE", ""))
        out.writeframes(pcm)
    audio = [block | {"sample": round(block["sample"] * RATE / rate)} for block in log["audio"]]
    args.timestamps_out.write_text(json.dumps(log | {"audio": audio}))
    codecs = observed["codecs"]
    result = {"decoder": observed["decoder"], "audio_decoder": observed["audioDecoder"],
              "video_codec": "h264" if codecs["video"].startswith(("avc1.", "avc3.")) else codecs["video"],
              "audio_codec": codecs["audio"], "decoded_sizes": decoded,
              "player": observed["player"], "receiver": {"presentation": observed["presentation"]}}
    if "latency_budget" in observed:
        result["latency_budget"] = observed["latency_budget"]
    return result


def leave_together(args):
    """Hold both roles until the receiver has written its media. The runner limits how long one may outlive the other."""
    # Rescaling a long capture is slow.
    written = args.control_dir / "written"
    if not args.sending:
        written.touch()
    while not written.exists():
        time.sleep(0.01)
