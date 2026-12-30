"""Grade a recorded Y4M/WAV pair against the stamped reference."""

import argparse
import itertools
import json
import math
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np

from . import audio, perceptual, video
from .av import registry
from .evidence import render
from .report import serialize
from .y4m import FPS, Video, decode


def _round_wait(epoch: int | None) -> bool:
    """Select alignment rules from the capture's declared epoch."""
    return type(epoch) is int and epoch >= 2


def clocks(path: Path, frames: int, samples: int):
    """Read presentations and map PCM samples to times relative to source start."""
    log = json.loads(path.read_text())
    origin = log["origin_ms"]

    if type(origin) not in (int, float) or not math.isfinite(origin):
        raise ValueError("invalid source origin")

    def relative(value):
        if type(value) not in (int, float) or not math.isfinite(value) or value < origin:
            raise ValueError("invalid presentation time")
        return value - origin

    shown = [
        video.Presentation(relative(entry["capture_ms"]), entry["width"], entry["height"])
        for entry in log["video"]
    ]
    if len(shown) != frames or any(a.capture_ms >= b.capture_ms for a, b in itertools.pairwise(shown)):
        raise ValueError("expected a strictly increasing timestamp per video frame")
    if any(type(size) is not int or size <= 0 for entry in shown for size in entry[1:]):
        raise ValueError("invalid native video size")
    clock = np.empty(samples)
    blocks = log["audio"]
    if not samples and blocks == []:
        return shown, clock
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
    return shown, clock


def startup(rows, latency, warmup_s):
    """Measure cold start over the whole run, relative to source start."""
    new = [row for row in rows if row["fresh"]]
    sharp = (row["capture_ms"] for row in new if (row["width"], row["height"]) == (1280, 720))
    return {
        "warmup_s": warmup_s,
        "time_to_first_frame_ms": new[0]["capture_ms"] if new else None,
        "time_to_720p_ms": next(sharp, None),
        "time_to_first_audio_ms": next(
            (index * 10 + value for index, value in enumerate(latency) if value is not None), None
        ),
    }


def grade(reference: Path, capture: Path, output: Path, warmup_s: int = 0, threads: int | None = None,
          *, drop_ms=None, recovery_ms=None, epoch: int | None = None):
    """Score media after the warmup, emitting evidence only after all backends succeed."""
    if threads is not None and (type(threads) is not int or threads < 1):
        raise ValueError("threads must be a positive integer")
    ref = Video(reference / "video.y4m")
    cap = Video(capture / "video.y4m")
    # Enlarging here as well would score a picture by who enlarged it.
    if (cap.width, cap.height) != (1280, 720):
        raise ValueError(f"expected a 1280x720 capture, got {cap.width}x{cap.height}")
    speech = audio.read_wav(reference / "audio.wav")
    pcm = audio.read_wav(capture / "audio.wav")
    if (
        (ref.width, ref.height, ref.rate) != (1280, 720, "30:1")
        or not len(ref)
        or len(ref) * audio.RATE != len(speech) * FPS
        or any(decode(ref, i) != i for i in range(len(ref)))
    ):
        raise ValueError("invalid stamped 720p30 reference or mismatched duration")
    if type(warmup_s) is not int or not 0 <= warmup_s < len(ref) / FPS:
        raise ValueError("warmup must be whole seconds within the reference")
    if drop_ms is not None or recovery_ms is not None:
        if drop_ms is None or recovery_ms is None or not warmup_s * 1000 < drop_ms < recovery_ms < len(ref) * video.FRAME_MS:
            raise ValueError("expected both drop and recovery, in order inside the scored clip")
    shown, clock = clocks(capture / "timestamps.json", len(cap), len(pcm))
    if any(entry.width > cap.width or entry.height > cap.height for entry in shown):
        raise ValueError("native video size exceeds the captured canvas")
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output.parent) as directory:
        temp = Path(directory)
        result = temp / "result"
        result.mkdir()
        # VMAF and the comparison encoder run at the same time. Share the
        # caller's budget between them instead of starting two full pools.
        threads = max(1, threads // 2) if threads is not None else None
        # Epoch 2 uses the nanosecond-rounded wait comparison. Retained Epoch 1
        # runs keep the original fail-safe float comparison forever.
        matches, latency = audio.align(speech, pcm, clock, round_wait=_round_wait(epoch))
        # The renderer needs the timeline, but not the perceptual scores.
        with ThreadPoolExecutor() as pool:
            sound = pool.submit(audio.score, speech, pcm, clock, matches, latency, temp, warmup_s)
            rows = video.timeline(ref, cap, shown, latency, warmup_s)
            visual = pool.submit(video.measure, ref, cap, rows, temp, warmup_s, threads,
                                 drop_ms=drop_ms, recovery_ms=recovery_ms)
            with (result / "timeline.jsonl").open("w") as file:
                for row in rows:
                    print(json.dumps(row, allow_nan=False), file=file)
            audio_end = audio.window(latency, clock, warmup_s * audio.RATE // audio.STEP)[1]
            render(reference, cap, rows, pcm, clock, audio_end, result / "comparison.mp4", warmup_s, threads)
        picture, sync = visual.result()
        report = serialize(startup(rows, latency, warmup_s), picture, sound.result(), sync,
                           dnsmos_model_sha256=perceptual.DNSMOS_MODEL[1])
        (result / "report.json").write_text(report)
        result.rename(output)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("reference", type=Path)
    parser.add_argument("capture", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--warmup", type=int, default=0, help="unscored leading seconds")
    parser.add_argument("--drop-ms", type=float, help="observed step-down time from source start")
    parser.add_argument("--recovery-ms", type=float, help="observed step-up time from source start")
    parser.add_argument("--threads", type=int, help="threads per VMAF filter and video encoder")
    parser.add_argument("--epoch", type=int, help="A/V epoch of the capture being graded")
    args = parser.parse_args()
    grade(args.reference, args.capture, args.output, args.warmup, args.threads,
          drop_ms=args.drop_ms, recovery_ms=args.recovery_ms, epoch=args.epoch)


if __name__ == "__main__":
    main()
