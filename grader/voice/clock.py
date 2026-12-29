"""Clock and alignment primitives shared by Voice runners and live adapters."""

import json
import math
from pathlib import Path

import numpy as np

from .. import audio
from .align import locate

RATE = 48_000

def _clock(path, samples):
    """Parse a monotonic capture clock relative to its declared origin."""
    if path is None:
        return np.arange(samples, dtype=np.float64) / 48, 0.0
    data = json.loads(Path(path).read_text())
    origin = data.get("origin_ms")
    blocks = data.get("audio")
    if type(origin) not in (int, float) or not math.isfinite(origin):
        raise ValueError("invalid voice timestamps")
    if not isinstance(blocks, list):
        raise ValueError("invalid voice timestamps")
    clock = np.empty(samples)
    if not samples:
        if blocks:
            raise ValueError("timestamps contain audio for an empty capture")
        return clock, float(origin)
    if not blocks or blocks[0].get("sample") != 0:
        raise ValueError("voice audio timestamps must start at sample zero")
    previous_time = None
    for index, block in enumerate(blocks):
        start = block.get("sample")
        end = blocks[index + 1].get("sample") if index + 1 < len(blocks) else samples
        capture = block.get("capture_ms")
        if (
            type(start) is not int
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
