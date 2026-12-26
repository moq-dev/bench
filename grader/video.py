"""Frame-matched perceptual scoring and presentation timing."""

import itertools
import json
import os
import subprocess
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import NamedTuple

import numpy as np

from .report import percentiles
from .y4m import CROP, FPS, FRAME_MS, Video, decode


class Presentation(NamedTuple):
    """When a captured frame was shown and the size the receiver decoded it at."""

    capture_ms: float
    width: int
    height: int


def _feed(pipe, video, indices):
    with pipe:
        for index in indices:
            pipe.write(video[index])


def vmaf(reference: Video, captured: Video, pairs, temp: Path, threads=None):
    """Score each advancing ID once, cropping both inputs at 720p."""
    if not pairs:
        return None
    crop = f"crop=1280:{720 - CROP}:0:{CROP}"
    graph = (
        f"[0:v]{crop}[cap];[1:v]{crop}[ref];"
        f"[cap][ref]libvmaf=log_fmt=json:log_path=vmaf.json:n_threads={threads or 4}"
    )
    raw = ["-f", "rawvideo", "-pix_fmt", "yuv420p", "-s", "1280x720", "-r", str(FPS)]
    filters = ["-filter_complex_threads", str(threads)] if threads else []
    # FFmpeg can read ahead on either input. Give each pipe its own writer
    # and close our read end immediately so an early exit wakes both.
    read, write = os.pipe()
    with os.fdopen(read, "rb") as reader, os.fdopen(write, "wb") as writer:
        command = ["ffmpeg", "-v", "error", *filters, *raw, "-i", "pipe:0", *raw, "-i", f"pipe:{read}",
                   "-lavfi", graph, "-f", "null", "-"]
        with subprocess.Popen(command, cwd=temp, stdin=subprocess.PIPE, pass_fds=(read,)) as process:
            reader.close()
            with ThreadPoolExecutor(1) as pool:
                ref = pool.submit(_feed, writer, reference, pairs)
                _feed(process.stdin, captured, pairs.values())
                ref.result()
    if process.returncode:
        raise subprocess.CalledProcessError(process.returncode, command)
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


def timeline(reference, captured, frames, audio_latency, warmup_s):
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
            audio = audio_latency[round(frame * FRAME_MS / 10)]
            if audio is not None:
                offset = audio - latency
            scored = frame >= warmup
            steady |= scored
        else:
            # An unreadable frame has only its presentation time.
            scored = steady or capture_ms >= warmup_s * 1000
        held = max(0, capture_ms - last_change - FRAME_MS) if last_change is not None else 0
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

    return rows


def measure(reference, captured, rows, temp, warmup_s, threads=None):
    """Score the advancing pairs and holds in the decoded timeline."""
    warmup = warmup_s * FPS
    scored = [row for row in rows if row["phase"] == "steady"]
    new = [row for row in scored if row["fresh"]]
    pairs = {row["frame_id"]: row["capture_index"] for row in new}
    offsets = [row["lip_sync_ms"] for row in new if row["lip_sync_ms"] is not None]

    # Clip every hold to the scored window. Its end accounts for a missing
    # tail even when the capture stops writing frames.
    start, end = playout_start(rows, warmup_s), playout_end(len(reference), rows)
    changes = [row["capture_ms"] for row in rows if row["fresh"]]
    # A prefix lost without any warmup is startup time, not a freeze.
    if warmup_s or not changes:
        changes.insert(0, -FRAME_MS)
    freezes = [
        max(0, after - max(start, before + FRAME_MS))
        for before, after in itertools.pairwise([*changes, end])
    ]
    elapsed = end - start
    video = {
        "latency_ms": percentiles([row["latency_ms"] for row in new]),
        "vmaf": vmaf(reference, captured, pairs, temp, threads),
        "frames_received_pct": 100 * len(pairs) / (len(reference) - warmup),
        "freeze_pct": round(100 * sum(freezes) / elapsed, 9),
        "max_freeze_ms": round(max(freezes), 9),
        "effective_fps": 1000 * len(pairs) / elapsed,
        "resolution_histogram": dict(Counter(f"{row['width']}x{row['height']}" for row in scored)),
    }
    sync = {"lip_sync_ms": percentiles(offsets)}
    for limit in (10, 45):
        passed = sum(abs(value) <= limit + 1e-6 for value in offsets)
        sync[f"within_{limit}ms_pct"] = 100 * passed / len(offsets) if offsets else None
    return video, sync
