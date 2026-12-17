"""Grade a recorded Y4M/WAV pair against the stamped reference."""

import argparse
import itertools
import json
import math
import tempfile
from pathlib import Path

import numpy as np

from . import audio, video
from .evidence import render
from .report import serialize
from .y4m import FPS, Video, decode


def clocks(path: Path, frames: int, samples: int):
    """Map media positions to presentation times relative to source start."""
    log = json.loads(path.read_text())
    origin = log["origin_ms"]

    if type(origin) not in (int, float) or not math.isfinite(origin):
        raise ValueError("invalid source origin")

    def relative(value):
        if type(value) not in (int, float) or not math.isfinite(value) or value < origin:
            raise ValueError("invalid presentation time")
        return value - origin

    times = [relative(value) for value in log["video_ms"]]
    if len(times) != frames or any(a >= b for a, b in itertools.pairwise(times)):
        raise ValueError("expected a strictly increasing timestamp per video frame")
    clock = np.empty(samples)
    blocks = log["audio"]
    if not samples and blocks == []:
        return times, clock
    if not blocks or blocks[0]["sample"] != 0:
        raise ValueError("missing first audio timestamp")
    for i, block in enumerate(blocks):
        start = block["sample"]
        end = blocks[i + 1]["sample"] if i + 1 < len(blocks) else samples
        timestamp = relative(block["capture_ms"])
        if type(start) is not int or not 0 <= start < end <= samples:
            raise ValueError("invalid audio sample range")
        if start and timestamp <= clock[start - 1]:
            raise ValueError("overlapping audio blocks")
        clock[start:end] = timestamp + np.arange(end - start) / 48
    return times, clock


def grade(reference: Path, capture: Path, output: Path):
    """Emit a complete evidence directory only after all backends succeed."""
    ref = Video(reference / "video.y4m")
    cap = Video(capture / "video.y4m")
    speech = audio.read_wav(reference / "audio.wav")
    pcm = audio.read_wav(capture / "audio.wav")
    if (
        (ref.width, ref.height, ref.rate) != (1280, 720, "30:1")
        or not len(ref)
        or len(ref) * audio.RATE != len(speech) * FPS
        or any(decode(ref, i) != i for i in range(len(ref)))
    ):
        raise ValueError("invalid stamped 720p30 reference or mismatched duration")
    times, clock = clocks(capture / "timestamps.json", len(cap), len(pcm))
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output.parent) as directory:
        temp = Path(directory)
        result = temp / "result"
        result.mkdir()
        sound, latency = audio.measure(speech, pcm, clock, temp)
        picture, sync, rows = video.measure(ref, cap, times, latency, temp)
        (result / "report.json").write_text(serialize(picture, sound, sync))
        with (result / "timeline.jsonl").open("w") as file:
            for row in rows:
                print(json.dumps(row, allow_nan=False), file=file)
        render(
            reference, cap, rows, pcm, clock, audio.window(latency, clock)[1], result / "comparison.mp4"
        )
        result.rename(output)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("reference", type=Path)
    parser.add_argument("capture", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    grade(args.reference, args.capture, args.output)


if __name__ == "__main__":
    main()
