"""Track Voice speech through codecs and jitter buffers without crediting concealment."""

from bisect import bisect_left, bisect_right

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
FULL_SCAN_BLOCKS = 64


def _better(left, right):
    """Choose the larger score, retaining the earlier node on ties."""
    if left is None:
        return right
    if right is None or left[0] > right[0] or (left[0] == right[0] and left[1] < right[1]):
        return left
    return right


class _DominanceMax:
    """Dynamic 2-D prefix maxima, indexed by offset and then playout position."""

    def __init__(self, offsets, positions):
        self.offsets = np.unique(offsets).tolist()
        leaves = max(1, len(self.offsets))
        self.size = 1 << (leaves - 1).bit_length()
        self.positions = [[] for _ in range(2 * self.size)]
        for offset, position in zip(offsets, positions):
            node = self.size + bisect_left(self.offsets, int(offset))
            while node:
                self.positions[node].append(int(position))
                node //= 2
        self.values = []
        for values in self.positions:
            coordinates = sorted(set(values))
            values[:] = coordinates
            self.values.append([None] * (len(coordinates) + 1))

    def update(self, offset, position, score, node_index):
        node = self.size + bisect_left(self.offsets, int(offset))
        item = (score, node_index)
        while node:
            index = bisect_left(self.positions[node], int(position)) + 1
            values = self.values[node]
            while index < len(values):
                values[index] = _better(values[index], item)
                index += index & -index
            node //= 2

    def _prefix(self, node, position):
        index = bisect_right(self.positions[node], int(position))
        result = None
        while index:
            result = _better(result, self.values[node][index])
            index -= index & -index
        return result

    def query(self, low, high, position):
        first = 0 if low is None else bisect_left(self.offsets, int(low))
        last = len(self.offsets) if high is None else bisect_right(self.offsets, int(high))
        first += self.size
        last += self.size
        result = None
        while first < last:
            if first & 1:
                result = _better(result, self._prefix(first, position))
                first += 1
            if last & 1:
                last -= 1
                result = _better(result, self._prefix(last, position))
            first //= 2
            last //= 2
        return result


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


def _candidates(reference, captured, full_scan_blocks):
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
    # A short Voice turn has only a few overlap-save blocks, where the complete
    # correlation remains the most reliable and inexpensive search. Long A/V
    # captures follow the previous offset and periodically re-acquire globally.
    full_scan = len(spectra) <= full_scan_blocks
    probe = 128
    search = 2 * audio.RATE // 10 // 4
    active = {}
    last_offset = None
    def target_norm(target):
        return max(np.linalg.norm(target), 1)

    def full_peaks(first, target):
        correlation = np.fft.irfft(spectra * np.conj(np.fft.rfft(target, size)), size)[:, :hop].reshape(-1)[: len(norm)]
        return [(4 * peak - pad - first * audio.STEP, score)
                for peak, score in ((peak, correlation[peak] / (norm[peak] * target_norm(target)))
                                    for peak in _peaks(target, norm, correlation))]

    def local_peaks(first, target):
        if not active:
            return []
        target_spectrum = np.fft.rfft(target, size)
        intervals = sorted((max((first * audio.STEP + offset + pad) // 4 - search, 0),
                            min((first * audio.STEP + offset + pad) // 4 + search + width, len(norm)))
                           for offset in active)
        merged = []
        for low, high in intervals:
            if not merged or low > merged[-1][1]:
                merged.append([low, high])
            else:
                merged[-1][1] = max(merged[-1][1], high)
        result = []
        for low, high in merged:
            if high <= low:
                continue
            correlation = np.zeros(high - low)
            first_block = max(low // hop, 0)
            last_block = min((high - 1) // hop, len(spectra) - 1)
            for block in range(first_block, last_block + 1):
                values = np.fft.irfft(spectra[block] * np.conj(target_spectrum), size)[:hop]
                start = block * hop
                left, right = max(low - start, 0), min(high - start, hop)
                correlation[start + left - low : start + right - low] = values[left:right]
            for peak in _peaks(target, norm[low:high], correlation):
                result.append((4 * (low + peak) - pad - first * audio.STEP,
                               correlation[peak] / (norm[low + peak] * target_norm(target))))
        return sorted(result, key=lambda item: item[1], reverse=True)[:PEAKS]

    for first in range(0, steps - ANCHOR // audio.STEP + 1):
        target = anchors[first * step_size : first * step_size + width]
        local = not full_scan and first and first % probe and active
        peaks = local_peaks(first, target) if local else full_peaks(first, target)
        fallback = False
        if local:
            best = max(peaks, key=lambda item: item[1], default=None)
            if best is None or best[1] < 0.65 or (last_offset is not None and abs(best[0] - last_offset) > 2 * audio.STEP):
                peaks = full_peaks(first, target)
                fallback = True
        offsets = set()
        for offset, score in peaks:
            offsets.add(offset)
            for step in range(max(0, first - 4), min(steps, first + 8)):
                found[step].add(offset)
        if offsets:
            for offset, score in peaks:
                old_score, _ = active.get(offset, (0, first))
                active[offset] = (max(score, old_score), first)
            active = {offset: value for offset, value in active.items() if first - value[1] <= 256}
            active = dict(sorted(active.items(), key=lambda item: item[1][0], reverse=True)[:16])
            if not fallback or last_offset is None:
                last_offset = max(peaks, key=lambda item: item[1])[0]
            elif max(score for _, score in peaks) >= 0.65:
                # A strong fallback has reacquired the stream after a real latency jump.
                last_offset = max(peaks, key=lambda item: item[1])[0]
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


def _nodes(reference, captured, clock, full_scan_blocks, *, round_wait: bool = False):
    """Return (step, position, score) for every step heard whole near a candidate offset."""
    ref, cap = _band(reference.astype(float)), _band(captured.astype(float))
    loud = np.cumsum(np.r_[0, captured.astype(float) ** 2])
    nodes = []
    for step, offsets in enumerate(_candidates(ref, cap, full_scan_blocks)):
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
            if audio.unbroken(clock, position, round_wait=round_wait):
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


def locate(reference, speech, captured, clock, full_scan_blocks: int | None = None, *, round_wait: bool = False):
    """Map 10 ms steps of the stamped reference to strictly advancing playout positions.

    Each step needs its own playout, except where the unstamped speech shows that a jitter
    buffer removed a pitch period. A capture of at most `full_scan_blocks` correlation blocks
    (default: FULL_SCAN_BLOCKS) is searched whole at every step.
    """
    blocks = FULL_SCAN_BLOCKS if full_scan_blocks is None else full_scan_blocks
    nodes = _nodes(reference, captured, clock, blocks, round_wait=round_wait)
    if not nodes:
        return {}
    steps, positions, scores = (np.array(column) for column in zip(*nodes))
    offsets = positions - steps * audio.STEP
    totals = scores.copy()
    previous = np.full(len(nodes), -1)
    frontier = _DominanceMax(offsets, positions)
    period_steps = ANCHOR // audio.STEP
    node = 0
    while node < len(nodes):
        first = node
        step = steps[node]
        while node < len(nodes) and steps[node] == step:
            node += 1
        for current in range(first, node):
            limit = positions[current] - audio.STEP + JITTER
            boundary = offsets[current] - JITTER
            best = None
            # Steady voicing also matches itself a pitch period later. Sliding there could claim up to
            # one lost step per 10 ms, so it costs that much. A real delay outlives the cost.
            # The five offset bands cover the exact clipped `later` values from the quadratic DP.
            for later in range(period_steps + 1):
                if later == 0:
                    low, high = boundary, None
                elif later == period_steps:
                    low, high = None, boundary - (later - 1) * audio.STEP - 1
                else:
                    low = boundary - later * audio.STEP
                    high = boundary - (later - 1) * audio.STEP - 1
                item = frontier.query(low, high, limit)
                if item is not None:
                    best = _better(best, (item[0] - later, item[1]))
            if best is not None and best[0] > 0:
                totals[current] += best[0]
                previous[current] = best[1]
        for current in range(first, node):
            frontier.update(offsets[current], positions[current], totals[current], current)
    matches, node = {}, int(totals.argmax())
    while node >= 0:
        matches[int(steps[node]) * audio.STEP] = int(positions[node])
        node = previous[node]
    return dict(sorted((matches | _spliced(speech.astype(float), matches)).items()))
