"""Clock and alignment primitives shared by Voice runners and live adapters."""

import json
import math
from pathlib import Path
from typing import NamedTuple

import numpy as np

from .. import audio
from . import registry
from .align import locate

RATE = 48_000
EPOCH = registry.SELECTED.number


class AgentClock(NamedTuple):
    """When the agent took each sample of the caller's speech, in ms after the origin."""

    heard: np.ndarray
    received: np.ndarray
    # The first sample of every chunk the stack handed over, or None when the hand-off is all there is.
    starts: np.ndarray | None
    origin_ms: float


def _read(timestamps):
    """Load a capture's log, which is a file or its parsed contents."""
    data = json.loads(Path(timestamps).read_text()) if isinstance(timestamps, (str, Path)) else timestamps
    if not isinstance(data, dict):
        raise ValueError("invalid voice timestamps")
    return data


def _clock(timestamps, samples):
    """Parse a monotonic capture clock relative to its declared origin."""
    return _handoffs(_read(timestamps), samples)


def _origin(data):
    origin = data.get("origin_ms")
    if type(origin) not in (int, float) or not math.isfinite(origin):
        raise ValueError("invalid voice timestamps")
    return float(origin)


def _handoffs(data, samples):
    origin, blocks = _origin(data), data.get("audio")
    if not isinstance(blocks, list):
        raise ValueError("invalid voice timestamps")
    clock = np.empty(samples)
    if not samples:
        if blocks:
            raise ValueError("timestamps contain audio for an empty capture")
        return clock, origin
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
    return clock, origin


def _receipts(data, samples):
    """Return each chunk's first sample, and when the stack handed it over in ms after the origin."""
    chunks = data["received"]
    if not isinstance(chunks, list) or bool(chunks) != bool(samples):
        raise ValueError("invalid voice receipts")
    starts = [chunk.get("sample") for chunk in chunks]
    times = [chunk.get("received_ms") for chunk in chunks]
    if (any(type(start) is not int for start in starts) or starts[:1] != [0][: len(starts)]
            or any(start >= end for start, end in zip(starts, [*starts[1:], samples]))
            or any(type(time) not in (int, float) or not math.isfinite(time) for time in times)):
        raise ValueError("invalid voice receipts")
    return np.array(starts, dtype=np.int64), np.array(times, dtype=float) - _origin(data)


def playout_floor(manifest):
    """Read the playout floor the agent observed, where null means that its stack applies none."""
    return manifest["agent"]["min_latency_ms"] or 0


def agent_clock(timestamps, samples, floor_ms=None):
    """Date every sample by when the stack handed over its whole chunk, and by when the agent took it.

    Chunks are used in order, so one waits for any before it. An agent that only gets audio as it
    plays logs no `received`, because its hand-off is the only time there is. From Epoch 4, every
    other agent logs nothing else, and this plays its chunks to it at 48 kHz.
    """
    data = _read(timestamps)
    if "received" not in data:
        heard, origin = _handoffs(data, samples)
        return AgentClock(heard, heard, None, origin)
    if EPOCH < 4:
        heard, origin = _handoffs(data, samples)
        starts, times = _receipts(data, samples)
        received = np.repeat(np.maximum.accumulate(times), np.diff([*starts, samples]))
        # An agent may round a chunk half a sample early onto the end of the one before it.
        if np.any(received > heard + 1 / 48):
            raise ValueError("voice audio was handed off before it was received")
        return AgentClock(heard, np.minimum(received, heard), starts, origin)
    if "audio" in data:
        raise ValueError("an agent that logs receipts must leave its playout clock to the harness")
    if type(floor_ms) is not int or floor_ms < 0:
        raise ValueError("voice receipts need the agent's observed playout floor")
    origin = _origin(data)
    starts, times = _receipts(data, samples)
    if not samples:
        return AgentClock(np.empty(0), np.empty(0), starts, origin)
    widths = np.diff([*starts, samples])
    received = np.repeat(np.maximum.accumulate(times), widths)
    # The floor runs from the first arrival, which a reordered packet can make a later chunk's.
    due = times.copy()
    due[0] = max(times.min() + floor_ms, times[0])
    # A chunk plays when it arrives or once the one before it ends: start[i] = max(due[i], start[i-1] + length[i-1]).
    played = np.maximum.accumulate(due - starts / 48)
    return AgentClock(np.repeat(played, widths) + np.arange(samples) / 48, received, starts, origin)


def _alignment(reference, capture, clock, corpus):
    """Return the alignment shared by every voice scoring path."""
    reference = np.asarray(reference, dtype=np.int16)
    capture = np.asarray(capture, dtype=np.int16)
    matches = locate(reference, _unstamp(reference, corpus), capture, clock, round_wait=EPOCH >= 4) if len(capture) else {}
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
