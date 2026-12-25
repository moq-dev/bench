"""Track Voice speech through codecs and jitter buffers without crediting concealment."""

import numpy as np

from .. import audio

# Codecs keep the waveform here. Below it Opus `voip` mode high-passes speech with a
# signal-dependent phase, and above it hybrid Opus switches coders.
BAND_HZ = (300, 5_000)
TAPS = audio.STEP + 1
# Speech that a jitter buffer time-stretches keeps one offset only between splices.
ANCHOR = 4 * audio.STEP
PEAKS = 4
# Codecs move the boundary between adjacent steps by a few samples.
JITTER = 8
# NetEq removes one pitch period of 2.5 to 15 ms, only where the speech repeats this closely
# (time_stretch.h, kMinLag, kMaxLag, kCorrelationThreshold), then waits 50 ms before the next
# (decision_logic.h, kMinTimescaleInterval).
PERIOD = (audio.RATE // 400, 15 * audio.RATE // 1000)
REPEATS = 0.9
SPLICE_STEPS = 5
# A step may wait less than this, in total, for a packet that brought the rest of it. No lost packet
# leaves so short a wait, as Opus packets last 2.5 ms or more (RFC 6716, section 2.1.4). It is also the
# strict end of the shortest silence that listeners notice in noise, 2 to 3 ms (Moore 1993,
# https://doi.org/10.1111/j.1749-6632.1993.tb22964.x).
MAX_WAIT_MS = 2


def _band(samples):
    """Keep the coherent band and flatten the spectral tilt of speech."""
    time = np.arange(TAPS) - TAPS // 2
    low, high = (2 * edge / audio.RATE * np.sinc(2 * edge / audio.RATE * time) for edge in BAND_HZ)
    kernel = np.convolve((high - low) * np.hanning(TAPS + 2)[1:-1], (1, -1))
    size = 1 << (len(samples) + len(kernel)).bit_length()
    filtered = np.fft.irfft(np.fft.rfft(samples, size) * np.fft.rfft(kernel, size), size)
    return filtered[TAPS // 2 : TAPS // 2 + len(samples)]


def _peaks(target, norm, correlation, floor=0.5):
    """Yield the strongest normalized correlation peaks at least 1.25 ms apart."""
    scores = correlation / (norm * max(np.linalg.norm(target), 1))
    for _ in range(PEAKS):
        peak = int(scores.argmax())
        if scores[peak] < floor:
            break
        scores[max(0, peak - 15) : peak + 16] = 0
        yield peak


def _candidates(reference, captured):
    """Return each 10 ms step's offsets worth testing, from correlation peaks at 12 kHz."""
    pad = 2 * audio.BLOCK
    # Zero padding lets a clipped first or last anchor establish timing.
    signal = np.pad(captured, (pad, pad + (-len(captured) % 4))).reshape(-1, 4).mean(axis=1, dtype=np.float32)
    anchors = reference[: len(reference) // audio.STEP * audio.STEP].reshape(-1, 4).mean(axis=1, dtype=np.float32)
    energy = np.cumsum(np.r_[0, signal.astype(float) ** 2])
    step_size, width = audio.STEP // 4, ANCHOR // 4
    norm = np.sqrt(np.maximum(energy[width:] - energy[:-width], 1))
    # Overlap-save: short blocks correlate one short anchor much faster than one long transform.
    size = 4096
    hop = size - width + 1
    padded = np.pad(signal, (0, size))
    spectra = np.fft.rfft([padded[start : start + size] for start in range(0, len(norm), hop)])
    steps = len(reference) // audio.STEP
    found = [set() for _ in range(steps)]
    for first in range(0, steps - ANCHOR // audio.STEP + 1):
        target = anchors[first * step_size : first * step_size + width]
        correlation = np.fft.irfft(spectra * np.conj(np.fft.rfft(target, size)), size)[:, :hop].reshape(-1)[: len(norm)]
        for peak in _peaks(target, norm, correlation):
            for step in range(max(0, first - 4), min(steps, first + 8)):
                found[step].add(4 * peak - pad - first * audio.STEP)
    # A shift inside the last anchor leaves less than one behind it, so search each final step
    # within 100 ms of the last known offsets. One step reaches 0.5 by chance over that range.
    tail = max(steps - 2 * ANCHOR // audio.STEP, 0)
    known = next((offsets for offsets in reversed(found) if offsets), set())
    for offsets in found[tail:]:
        known = known | offsets
    norm = np.sqrt(np.maximum(energy[step_size:] - energy[:-step_size], 1))
    for step in range(tail, steps):
        target = anchors[step * step_size : (step + 1) * step_size]
        for offset in sorted(known):
            low = max((step * audio.STEP + offset + pad - audio.BLOCK) // 4, 0)
            span = slice(low, low + audio.BLOCK // 2 + 1)
            if len(signal[low : span.stop + step_size - 1]) < audio.BLOCK // 2 + step_size:
                continue
            correlation = np.correlate(signal[low : span.stop + step_size - 1], target)
            found[step].update(4 * (low + peak) - pad - step * audio.STEP for peak in _peaks(target, norm[span], correlation, 0.7))
    return found


def _nodes(reference, captured, clock):
    """Return (step, position, score) for every step heard whole near a candidate offset."""
    ref, cap = _band(reference.astype(float)), _band(captured.astype(float))
    loud = np.cumsum(np.r_[0, captured.astype(float) ** 2])
    nodes = []
    for step, offsets in enumerate(_candidates(ref, cap)):
        sample = step * audio.STEP
        target = ref[sample : sample + audio.STEP]
        best = {}
        for offset in sorted(offsets):
            first = max(sample + offset - JITTER, 0)
            span = cap[first : sample + offset + JITTER + audio.STEP]
            if len(span) < audio.STEP:
                continue
            energy = np.cumsum(np.r_[0, span**2])
            norm = np.sqrt(np.maximum(energy[audio.STEP :] - energy[: -audio.STEP], 1))
            scores = np.correlate(span, target) / (norm * max(np.linalg.norm(target), 1))
            peak = int(scores.argmax())
            position = first + peak
            if scores[peak] < 0.5 or loud[position + audio.STEP] - loud[position] < audio.STEP * 32**2:
                continue
            if clock[position + audio.STEP - 1] - clock[position] - (audio.STEP - 1) * 1000 / audio.RATE < MAX_WAIT_MS:
                best[position] = float(scores[peak])
        nodes += [(step, position, score) for position, score in best.items()]
    return nodes


def _spliced(speech, matches):
    """Return the steps that survive only as the crossfade over a removed pitch period.

    Removing one loses no speech, but its steps share the crossfade. Lost audio fails the lag
    limits, or does not repeat at the exact lag by which playout moved for good.
    """
    found = {}
    known = sorted(matches)
    ready = 0
    for before, after in zip(known, known[1:]):
        lag = after - before - (matches[after] - matches[before])
        missing = (after - before) // audio.STEP - 1
        if missing not in (1, 2) or not PERIOD[0] <= lag <= PERIOD[1] or before < ready:
            continue
        starts = range(before, min(after, len(speech) - 2 * lag) + 1, JITTER)
        if any(audio.similarity(speech[start : start + lag], speech[start + lag : start + 2 * lag]) > REPEATS for start in starts):
            for step in range(1, missing + 1):
                found[before + step * audio.STEP] = matches[before] + (matches[after] - matches[before]) * step // (missing + 1)
            # The heard steps around each splice reach up to one step into the wait.
            ready = after + (SPLICE_STEPS - 2) * audio.STEP
    return found


def locate(reference, speech, captured, clock):
    """Map 10 ms steps of the stamped reference to strictly advancing playout positions.

    Each step needs its own playout, except where the unstamped speech shows that a jitter
    buffer removed a pitch period.
    """
    nodes = _nodes(reference, captured, clock)
    if not nodes:
        return {}
    steps, positions, scores = (np.array(column) for column in zip(*nodes))
    offsets = positions - steps * audio.STEP
    totals = scores.copy()
    previous = np.full(len(nodes), -1)
    for node, first in enumerate(np.searchsorted(steps, steps)):
        # Steady voicing also matches itself a pitch period later. Sliding there could claim up to
        # one lost step per 10 ms, so it costs that much. A real delay outlives the cost.
        later = np.clip(np.ceil((offsets[node] - offsets[:first] - JITTER) / audio.STEP), 0, ANCHOR // audio.STEP)
        # The best path to any earlier step that finished playing before this one starts.
        before = np.where(positions[:first] + audio.STEP - JITTER <= positions[node], totals[:first] - later, 0)
        if len(before) and before.max() > 0:
            previous[node] = before.argmax()
            totals[node] += before.max()
    matches, node = {}, int(totals.argmax())
    while node >= 0:
        matches[int(steps[node]) * audio.STEP] = int(positions[node])
        node = previous[node]
    return dict(sorted((matches | _spliced(speech.astype(float), matches)).items()))
