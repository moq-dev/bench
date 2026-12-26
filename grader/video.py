"""Frame-matched perceptual scoring and presentation timing."""

import itertools
import json
import subprocess
from collections import Counter
from pathlib import Path
from typing import NamedTuple

import numpy as np

from .report import percentiles
from .y4m import CROP, FPS, FRAME_MS, Video, decode


# WebRTC Stats freeze criterion, using the fixed source cadence.
FREEZE_THRESHOLD_MS = max(3 * FRAME_MS, FRAME_MS + 150.0)


def audio_at_frame(latency, frame):
    """Interpolate 10 ms source steps, never reaching past half a step for a lone match."""
    step, remainder = divmod(frame * 100, FPS)
    left = latency[step]
    if not remainder:
        return left
    right = latency[step + 1]
    if left is None or right is None:
        return left if remainder * 2 < FPS else right
    return left + (right - left) * remainder / FPS


def freeze(before, after, start):
    """Charge only the excess over a frame, clipping a qualifying gap at the window."""
    if round(after - before, 9) < round(FREEZE_THRESHOLD_MS, 9):
        return 0
    return max(0, after - max(start, before + FRAME_MS))


class Presentation(NamedTuple):
    """When a captured frame was shown and the size the receiver decoded it at."""

    capture_ms: float
    width: int
    height: int


def vmaf(reference: Video, captured: Video, pairs, temp: Path):
    """Score each advancing ID once, cropping both inputs at 720p."""
    if not pairs:
        return None
    command = ["ffmpeg", "-v", "error"]
    for video, indices, name in ((captured, pairs.values(), "cap"), (reference, pairs, "ref")):
        with (temp / name).open("wb") as file:
            for index in indices:
                file.write(video[index])
        command.extend(
            [
                "-f",
                "rawvideo",
                "-pix_fmt",
                "yuv420p",
                "-s",
                f"{video.width}x{video.height}",
                "-r",
                str(FPS),
                "-i",
                name,
            ]
        )
    crop = f"crop=1280:{720 - CROP}:0:{CROP}"
    graph = (
        f"[0:v]{crop}[cap];[1:v]{crop}[ref];"
        "[cap][ref]libvmaf=log_fmt=json:log_path=vmaf.json:n_threads=4"
    )
    subprocess.run([*command, "-lavfi", graph, "-f", "null", "-"], cwd=temp, check=True)
    frames = json.loads((temp / "vmaf.json").read_text())["frames"]
    scores = [row["metrics"]["vmaf"] for row in frames]
    if len(scores) != len(pairs):
        raise ValueError("incomplete VMAF output")
    return {"mean": float(np.mean(scores)), "p05": float(np.percentile(scores, 5))}


def playout_start(rows, warmup_s):
    """Project the first scored frame from playout before the warmup deadline.

    A stall or queue that builds across the boundary cannot push the window
    back and hide its own delay. Without a warmup, start at the first new frame.
    """
    new = [row for row in rows if row["fresh"]]
    if not new:
        return warmup_s * 1000
    first = next((row for row in new if row["phase"] == "steady"), new[-1])["latency_ms"]
    if not warmup_s:
        return first
    before = [row["latency_ms"] for row in new if row["capture_ms"] <= warmup_s * 1000]
    return warmup_s * 1000 + min(first, before[-1] if before else 0)


def playout_end(count, rows):
    """Extend the last newly presented frame only through missing source IDs."""
    last = next((row for row in reversed(rows) if row["fresh"]), None)
    return count * FRAME_MS + (last["latency_ms"] if last else 0)


def measure(reference, captured, frames, audio_latency, temp, warmup_s=0):
    """Pair audio and video by source time, never by capture array position."""
    warmup = warmup_s * FPS
    rows = []
    newest, last_change, steady = -1, None, False
    for index, (capture_ms, width, height) in enumerate(frames):
        frame = decode(captured, index)
        if frame is not None and frame >= len(reference):
            raise ValueError("barcode outside reference")
        fresh = frame is not None and frame > newest
        latency = offset = None
        if frame is not None:
            latency = capture_ms - frame * FRAME_MS
            audio = audio_at_frame(audio_latency, frame)
            if audio is not None:
                offset = audio - latency
            scored = frame >= warmup
            steady |= scored
        else:
            # An unreadable frame has only its presentation time.
            scored = steady or capture_ms >= warmup_s * 1000
        held = freeze(last_change, capture_ms, 0) if last_change is not None else 0
        if fresh:
            newest, last_change = frame, capture_ms
        rows.append(
            {
                "capture_index": index,
                "phase": "steady" if scored else "warmup",
                "frame_id": frame,
                "capture_ms": capture_ms,
                "latency_ms": latency,
                "lip_sync_ms": offset,
                "fresh": fresh,
                "freeze_ms": 0 if fresh else held,
                "width": width,
                "height": height,
            }
        )

    scored = [row for row in rows if row["phase"] == "steady"]
    new = [row for row in scored if row["fresh"]]
    pairs = {row["frame_id"]: row["capture_index"] for row in new}
    offsets = [row["lip_sync_ms"] for row in new if row["lip_sync_ms"] is not None]

    # Clip every hold to the scored window. Its end accounts for a missing
    # tail even when the capture stops writing frames.
    start, end = playout_start(rows, warmup_s), playout_end(len(reference), rows)
    changes = [row["capture_ms"] for row in rows if row["fresh"]]
    # A missing prefix is due at the window start. Keep any actual hold across warmup.
    if not changes or changes[0] > start:
        changes.insert(0, start - FRAME_MS)
    freezes = [freeze(before, after, start) for before, after in itertools.pairwise([*changes, end])]
    jitter = [abs(b["capture_ms"] - a["capture_ms"] - FRAME_MS) for a, b in itertools.pairwise(new)]
    elapsed = end - start
    video = {
        "latency_ms": percentiles([row["latency_ms"] for row in new]),
        "vmaf": vmaf(reference, captured, pairs, temp),
        "frames_received_pct": 100 * len(pairs) / (len(reference) - warmup),
        "freeze_pct": round(100 * sum(freezes) / elapsed, 9),
        "max_freeze_ms": round(max(freezes), 9),
        "cadence_jitter_ms": round(float(np.percentile(jitter, 95)), 9) if jitter else None,
        "unreadable_frames": sum(row["frame_id"] is None for row in scored),
        "effective_fps": 1000 * len(pairs) / max(elapsed, (len(reference) - warmup) * FRAME_MS),
        "resolution_histogram": dict(Counter(f"{row['width']}x{row['height']}" for row in scored)),
    }
    lip_sync = percentiles(offsets)
    if lip_sync is not None:
        lip_sync["p05"] = float(np.percentile(offsets, 5))
        lip_sync["abs_p95"] = float(np.percentile(np.abs(offsets), 95))
    sync = {"lip_sync_ms": lip_sync}
    for limit in (10, 45):
        passed = sum(abs(value) <= limit + 1e-6 for value in offsets)
        sync[f"within_{limit}ms_pct"] = 100 * passed / len(offsets) if offsets else None
    return video, sync, rows
