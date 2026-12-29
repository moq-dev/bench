"""Clock and alignment primitives shared by Voice runners and live adapters."""

import json
import math
from pathlib import Path

import numpy as np

from .. import audio
from .align import locate

RATE = 48_000


def _clock(path, samples, min_latency_ms=0):
    if path is None:
        raise ValueError("missing voice timestamps")
    return _parse_clock(json.loads(Path(path).read_text()), samples, min_latency_ms)


def _parse_clock(data, samples, min_latency_ms):
    """Parse a monotonic capture clock relative to its declared origin."""
    if not isinstance(data, dict):
        raise ValueError("invalid voice timestamps")
    if "audio" not in data and "received" in data:
        paced, _, origin = _receipt_clocks({**data, "min_latency_ms": min_latency_ms}, samples)
        return paced, origin
    origin = data.get("origin_ms")
    blocks = data.get("audio")
    if type(origin) not in (int, float) or not math.isfinite(origin) or not isinstance(blocks, list):
        raise ValueError("invalid voice timestamps")
    clock = np.empty(samples)
    if not samples:
        if blocks:
            raise ValueError("timestamps contain audio for an empty capture")
        return clock, float(origin)
    if not blocks or not all(isinstance(block, dict) for block in blocks) or blocks[0].get("sample") != 0:
        raise ValueError("voice audio timestamps must start at sample zero")
    previous_time = None
    for index, block in enumerate(blocks):
        start = block.get("sample")
        end = blocks[index + 1].get("sample") if index + 1 < len(blocks) else samples
        capture = block.get("capture_ms")
        if (
            type(start) is not int or type(end) is not int
            or not 0 <= start < end <= samples
            or type(capture) not in (int, float)
            or not math.isfinite(capture)
            or (previous_time is not None and capture <= previous_time)
        ):
            raise ValueError("invalid voice audio timestamp range")
        previous_time = capture
        clock[start:end] = capture - origin + np.arange(end - start) / 48
    if not np.isfinite(clock).all() or np.any(np.diff(clock) <= 0):
        raise ValueError("voice audio clock is not strictly increasing")
    return clock, float(origin)


def _receipt_clocks(data_or_path, samples):
    """Project raw agent chunk receipts onto arrival and one-times playback clocks.

    Agent adapters in Voice Epoch 4 only report when each decoded chunk reached the
    agent. This shared projection preserves the receiver's reorder/drop decision and
    applies the same real-time pacing formula to every non-device agent.
    """
    data = json.loads(Path(data_or_path).read_text()) if isinstance(data_or_path, (str, Path)) else data_or_path
    origin = data.get("origin_ms")
    chunks = data.get("received")
    if type(origin) not in (int, float) or not math.isfinite(origin) or not isinstance(chunks, list):
        raise ValueError("invalid voice receipts")
    if not samples:
        if chunks:
            raise ValueError("timestamps contain receipts for an empty capture")
        return np.empty(0), np.empty(0), float(origin)
    starts = [chunk.get("sample") for chunk in chunks]
    times = [chunk.get("received_ms") for chunk in chunks]
    if (not starts or starts[0] != 0 or any(type(start) is not int for start in starts)
            or any(start >= end for start, end in zip(starts, [*starts[1:], samples]))
            or starts[-1] >= samples
            or any(type(time) not in (int, float) or not math.isfinite(time) for time in times)):
        raise ValueError("invalid voice receipts")
    arrival_starts = np.maximum.accumulate(np.asarray(times, dtype=float)) - float(origin)
    widths = np.diff([*starts, samples])
    arrival = np.repeat(arrival_starts, widths)
    paced_starts = np.empty(len(starts), dtype=float)
    end = float("-inf")
    floor = data.get("min_latency_ms", 0)
    if type(floor) not in (int, float) or not math.isfinite(floor) or floor < 0:
        raise ValueError("invalid voice playout floor")
    for index, (start, received) in enumerate(zip(starts, arrival_starts, strict=True)):
        paced_starts[index] = max(received, end)
        if index == 0:
            paced_starts[index] += float(floor)
        end = paced_starts[index] + widths[index] / 48
    paced = np.repeat(paced_starts, widths) + np.concatenate(
        [np.arange(width, dtype=float) / 48 for width in widths]
    )
    return paced, arrival, float(origin)
def _alignment(reference, capture, clock, corpus):
    """Return the alignment shared by every voice scoring path."""
    reference = np.asarray(reference, dtype=np.int16)
    capture = np.asarray(capture, dtype=np.int16)
    matches = locate(reference, _unstamp(reference, corpus), capture, clock) if len(capture) else {}
    latency = [None] * (len(reference) // audio.STEP)
    for sample, position in matches.items():
        latency[sample // audio.STEP] = float(clock[position] - sample / 48)
    return matches, latency
def _unstamp(samples, corpus):
    pilot = audio.pilot(len(samples), corpus)
    return np.clip(np.asarray(samples, dtype=np.int32) - pilot, -32768, 32767).astype(np.int16)
def manifests(directory, captures, workers):
    """Split triples evenly across workers, keeping each capture on one worker."""
    for index in range(min(workers, len(captures))):
        path = directory / f"worker-{index}.json"
        path.write_text(json.dumps([list(map(str, job)) for job in captures[index::workers]]))
        yield path
