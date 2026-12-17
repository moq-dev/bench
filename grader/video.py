"""Frame-matched perceptual scoring and presentation timing."""

import json
import subprocess
from pathlib import Path

import numpy as np

from .report import percentiles
from .y4m import CROP, FPS, FRAME_MS, Video, decode


def vmaf(reference: Video, captured: Video, pairs, temp: Path):
    """Score each distinct received ID once, cropping both inputs at 720p."""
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
        f"[0:v]scale=1280:720:flags=bicubic,{crop}[cap];[1:v]{crop}[ref];"
        "[cap][ref]libvmaf=log_fmt=json:log_path=vmaf.json:n_threads=4"
    )
    subprocess.run([*command, "-lavfi", graph, "-f", "null", "-"], cwd=temp, check=True)
    frames = json.loads((temp / "vmaf.json").read_text())["frames"]
    scores = [row["metrics"]["vmaf"] for row in frames]
    if len(scores) != len(pairs):
        raise ValueError("incomplete VMAF output")
    return {"mean": float(np.mean(scores)), "p05": float(np.percentile(scores, 5))}


def playout_end(count, rows):
    """Extend the last newly presented frame only through missing source IDs."""
    last = next((row for row in reversed(rows) if row["fresh"]), None)
    return count * FRAME_MS + (last["latency_ms"] if last else 0)


def measure(reference, captured, times, audio_latency, temp):
    """Pair audio and video by source time, never by capture array position."""
    pairs = {}
    rows, latencies, offsets, freezes = [], [], [], []
    last_change = None
    duration = len(reference) * FRAME_MS
    for index, capture_ms in enumerate(times):
        frame = decode(captured, index)
        if frame is not None and frame >= len(reference):
            raise ValueError("barcode outside reference")
        fresh = frame is not None and frame not in pairs and len(reference) - 1 not in pairs
        latency = offset = None
        if frame is not None:
            latency = capture_ms - frame * FRAME_MS
            audio = audio_latency[round(frame * FRAME_MS / 10)]
            if audio is not None:
                offset = audio - latency
        held = max(0, capture_ms - last_change - FRAME_MS) if last_change is not None else 0
        if fresh:
            if last_change is not None:
                freezes.append(held)
            last_change = capture_ms
            pairs[frame] = index
            latencies.append(latency)
            if offset is not None:
                offsets.append(offset)
        rows.append(
            {
                "capture_index": index,
                "frame_id": frame,
                "capture_ms": capture_ms,
                "latency_ms": latency,
                "lip_sync_ms": offset,
                "fresh": fresh,
                "freeze_ms": 0 if fresh else held,
                "width": captured.width,
                "height": captured.height,
            }
        )

    # Account for a missing tail even when the capture stops writing frames.
    if pairs:
        first = next(iter(pairs))
        start = latencies[0]
        end = playout_end(len(reference), rows)
        freezes.append(max(0, end - last_change - FRAME_MS))
        elapsed = end - start
    else:
        elapsed = duration
        freezes.append(duration)
    video = {
        "latency_ms": percentiles(latencies),
        "vmaf": vmaf(reference, captured, pairs, temp),
        "frames_received_pct": 100 * len(pairs) / len(reference),
        "freeze_pct": round(100 * sum(freezes) / elapsed, 9),
        "max_freeze_ms": round(max(freezes), 9),
        "effective_fps": 1000 * len(pairs) / elapsed,
        "resolution_histogram": {f"{captured.width}x{captured.height}": len(captured)},
        "ttff_ms": times[pairs[first]] if pairs else None,
    }
    sync = {"lip_sync_ms": percentiles(offsets)}
    for limit in (10, 45):
        passed = sum(abs(value) <= limit + 1e-6 for value in offsets)
        sync[f"within_{limit}ms_pct"] = 100 * passed / len(offsets) if offsets else None
    return video, sync, rows
