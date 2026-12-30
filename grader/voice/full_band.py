"""Frozen pre-v11 A/V baseline used only for Voice calibration and regression tests."""

from bisect import bisect_right

import numpy as np

from ..audio import BLOCK, STEP, unbroken


def tail_shifts(reference, padded, tail, bases):
    """Search within 100 ms of known shifts for each 10 ms step of a partial block."""
    found = set()
    for sample in range(tail, len(reference) - STEP + 1, STEP):
        target = reference[sample : sample + STEP].astype(float)
        for base in bases:
            # Shifts index the capture, which starts BLOCK samples into padded.
            first = max(sample + base, 0)
            span = padded[first : sample + base + 2 * BLOCK + STEP]
            if len(span) < STEP:
                continue
            energy = np.cumsum(np.r_[0, span**2])
            norm = np.sqrt(np.maximum(energy[STEP:] - energy[:-STEP], 1))
            scores = np.correlate(span, target) / (norm * max(np.linalg.norm(target), 1))
            for _ in range(4):
                peak = int(scores.argmax())
                if scores[peak] < 0.5:
                    break
                scores[max(0, peak - STEP // 2) : peak + STEP // 2] = 0
                found.add(first + peak - BLOCK - sample)
    return found


def locate(reference, captured, clock, *, round_wait: bool = False):
    """Use correlation peaks to map complete 10 ms intervals in playback order."""
    # Zero padding lets a clipped first or last anchor establish timing.
    padded = np.pad(captured.astype(float), (BLOCK, BLOCK + (-len(captured) % 8)))
    signal = padded.reshape(-1, 8).mean(axis=1)
    width = BLOCK // 8
    size = 1 << (len(signal) + width - 1).bit_length()
    spectrum = np.fft.rfft(signal, size)
    energy = np.cumsum(np.r_[0, signal**2])
    norm = np.sqrt(np.maximum(energy[width:] - energy[:-width], 1))
    anchors = {}
    starts = list(range(0, len(reference) - BLOCK + 1, BLOCK))
    # A partial final block borrows earlier audio to fill its own anchor.
    tail = len(reference) // BLOCK * BLOCK
    end = len(reference) // STEP * STEP
    if starts and end > tail:
        starts.append(end - BLOCK)
    for start in starts:
        target = reference[start : start + BLOCK].astype(float)
        anchor = target.reshape(-1, 8).mean(axis=1)
        corr = np.fft.irfft(spectrum * np.fft.rfft(anchor[::-1], size), size)[
            width - 1 : len(signal)
        ]
        scores = corr / (norm * max(np.linalg.norm(anchor), 1))
        peaks = []
        for _ in range(4):
            peak = int(scores.argmax())
            if scores[peak] < 0.5:
                break
            scores[max(0, peak - width // 2) : peak + width // 2] = 0
            guess = peak * 8
            best = max(
                range(max(guess - 7, 0), min(guess + 8, len(padded) - BLOCK + 1)),
                key=lambda pos: np.dot(target, padded[pos : pos + BLOCK]),
            )
            peaks.append(best - BLOCK - start)
        if peaks:
            anchors[start] = peaks
    if starts and end > tail:
        # No later anchor covers a shift inside the partial block, so look for
        # each step near the shifts of its own anchor and the last whole one.
        bases = set(anchors.pop(end - BLOCK, ()))
        bases.update(anchors[max(anchors)] if anchors else ())
        anchors[tail] = bases | tail_shifts(reference, padded, tail, bases)

    # Expand each anchor locally. Opus can move adjacent 10 ms boundaries by a
    # few samples even when the transport clock is constant. A broad local
    # search lets the path choose those boundaries instead of dropping a window.
    shifts = {}
    for sample in range(0, end, STEP):
        block = sample // BLOCK * BLOCK
        values = set()
        for anchor in (block - BLOCK, block, block + BLOCK):
            for shift in anchors.get(anchor, ()):
                values.update(range(shift - 24, shift + 25))
        shifts[sample] = values

    # Dynamic programming over end positions enforces playback order and the
    # full-window no-overlap invariant while maximizing accepted correlation.
    # Integer PCM keeps these sums exact, so batching them cannot move a score.
    samples = captured.astype(float)
    energy = np.cumsum(np.r_[0, captured.astype(np.int64) ** 2])
    ends, paths = [0], [(0.0, None)]
    for sample in range(0, end, STEP):
        ref = reference[sample : sample + STEP].astype(float)
        pos = sample + np.array(sorted(shifts[sample]), dtype=np.int64)
        pos = pos[(pos >= 0) & (pos + STEP <= len(captured))]
        pos = pos[unbroken(clock, pos, round_wait=round_wait)]
        norm = np.sqrt(energy[pos + STEP] - energy[pos])
        loud = norm >= 32 * np.sqrt(STEP)
        pos, norm = pos[loud], norm[loud]
        chunks = samples[pos[:, None] + np.arange(STEP)]
        # einsum stays on one core, where BLAS would wake every core for each tiny product.
        dots = np.einsum("ij,j->i", chunks, ref)
        pending = []
        for start, score in zip(pos.tolist(), dots / (max(np.linalg.norm(ref), 1) * norm)):
            if score < 0.5:
                continue
            i = bisect_right(ends, start) - 1
            pending.append((start + STEP, paths[i][0] + score, (sample, start, paths[i][1])))
        for end, total, path in pending:
            i = bisect_right(ends, end)
            if paths[i - 1][0] >= total:
                continue
            if ends[i - 1] == end:
                i -= 1
            j = i
            while j < len(paths) and paths[j][0] <= total:
                j += 1
            ends[i:j], paths[i:j] = [end], [(total, path)]

    path = paths[-1][1]
    matches = {}
    while path:
        sample, pos, path = path
        matches[sample] = pos
    return matches
