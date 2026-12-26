"""Locate speech in captured PCM independently of the video clock."""

import csv
import subprocess
import wave
from pathlib import Path

import numpy as np
from bisect import bisect_right

from . import perceptual
from .report import percentiles

RATE = 48_000
BLOCK = RATE // 10
STEP = RATE // 100
# A step may wait less than this, in total, for a packet that brought the rest of it. No lost packet
# leaves so short a wait, as Opus packets last 2.5 ms or more (RFC 6716, section 2.1.4). It is also the
# strict end of the shortest silence that listeners notice in noise, 2 to 3 ms (Moore 1993,
# https://doi.org/10.1111/j.1749-6632.1993.tb22964.x).
MAX_WAIT_MS = 2
VOICE_PILOT_AMPLITUDE = 400


def read_wav(path: Path) -> np.ndarray:
    """Require exactly the PCM format used by the full-band model."""
    with wave.open(str(path), "rb") as file:
        if (file.getframerate(), file.getnchannels(), file.getsampwidth()) != (RATE, 1, 2):
            raise ValueError("expected 48 kHz mono PCM16 WAV")
        count = file.getnframes()
        samples = np.frombuffer(file.readframes(count), dtype="<i2")
        if len(samples) != count:
            raise ValueError("truncated WAV")
        return samples


def write_wav(path: Path, samples: np.ndarray):
    """Write 48 kHz mono PCM16."""
    with wave.open(str(path), "wb") as file:
        file.setparams((1, 2, RATE, 0, "NONE", ""))
        file.writeframes(samples.astype("<i2").tobytes())


def unbroken(clock, position):
    """Return whether the 10 ms step at each position plays without a stall. Both suites use this rule."""
    return clock[position + STEP - 1] - clock[position] - (STEP - 1) * 1000 / RATE < MAX_WAIT_MS


def similarity(reference, chunk):
    """Correlate two spans, or return zero when the captured one is silent."""
    norm = np.linalg.norm(chunk)
    if norm < 32 * np.sqrt(len(chunk)):
        return 0.0
    return np.dot(reference, chunk) / (max(np.linalg.norm(reference), 1) * norm)


def pilot(samples, corpus=None):
    """Return the deterministic 6 kchip/s pilot sequence used by both stampers."""
    config = corpus if isinstance(corpus, dict) else {}
    seed = int(config.get("pilot_seed", 1))
    amplitude = int(config.get("pilot_amplitude", VOICE_PILOT_AMPLITUDE))
    return np.random.default_rng(seed).choice([-amplitude, amplitude], (samples + 7) // 8).repeat(8)[:samples]


def cancel_matches(capture, reference, matches, corpus=None, *, fit_gain=False):
    clean = np.array(capture, dtype=np.float64)
    chips = pilot(len(reference), corpus)
    whole = len(reference) // STEP * STEP
    cancelled = 0
    for sample, position in sorted(matches.items()):
        length = STEP
        if sample + length == whole < len(reference):
            # The leftover under 10 ms earns no tick. Cancel it only where the
            # capture demonstrably continues the final matched step.
            stub = clean[position + length : position + length + len(reference) - whole]
            if len(stub) and similarity(reference[whole : whole + len(stub)].astype(float), stub) >= 0.5:
                length += len(stub)
        # Steps that share a time-stretched crossfade must not subtract the pilot twice.
        shared = max(cancelled - position, 0)
        cancelled = position + length
        chunk = clean[position + shared : position + length]
        pattern = chips[sample + shared : sample + length]
        # AEC and gain control can attenuate the injected pilot even in pauses.
        gain = (chunk @ pattern) / (pattern @ pattern) if fit_gain and pattern.any() else 1
        chunk -= gain * pattern
    return np.clip(clean, -32768, 32767).astype(np.int16)


def materialize_playout(clean, clock):
    """Insert silence only for real inter-block waits, never accumulate clock jitter."""
    if len(clean) != len(clock):
        raise ValueError("capture and clock lengths differ")
    # Compare at nanosecond precision so subtracting sample timestamps cannot
    # round an exact 2 ms wait below the boundary.
    waits = np.round(np.diff(clock) - 1000 / RATE, 6)
    gaps = np.flatnonzero(waits >= MAX_WAIT_MS)
    if not len(gaps):
        return clean
    pieces = []
    start = 0
    for gap in gaps:
        pieces.append(clean[start:gap + 1])
        pieces.append(np.zeros(round(waits[gap] * RATE / 1000), dtype=clean.dtype))
        start = gap + 1
    return np.concatenate([*pieces, clean[start:]])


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


def locate(reference, captured, clock):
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
        pos = pos[unbroken(clock, pos)]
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


def window(latency, clock, first=0):
    """Project the playout of intervals from first on, covering a missing prefix and tail."""
    known = [value for value in latency[first:] if value is not None]
    if not known:
        # Without a scored match, the last warmup match is the best estimate.
        known = [value for value in latency[:first] if value is not None][-1:]
    if not known:
        known = [clock[0] if len(clock) else 0]
    # A stall across the boundary cannot push the window back and hide its silence.
    before = [
        value
        for index, value in enumerate(latency[:first])
        if value is not None and index * 10 + value <= first * 10
    ]
    return first * 10 + min([known[0], *before[-1:]]), len(latency) * 10 + known[-1]


def playout_region(latency, clock, first=0, *, warmup_end=0, tail=0):
    """Exclude recorder lead-in and drain time, retaining unmatched sound within the turn."""
    start, end = window(latency, clock, first)
    left, right = np.searchsorted(clock, np.array([start, end + tail / 48]) - 0.5 / 48)
    return slice(max(left, warmup_end), right)


def interruptions(captured, clock, latency, first=0):
    """Count quiet or missing playout intervals independently of correlation."""
    start, end = window(latency, clock, first)
    ticks = np.rint((clock - start) * 48).astype(np.int64) // STEP
    # Ignore playout before the window, retain gaps, and charge for a missing tail.
    length = round((end - start) / 10)
    bins, indices = np.unique(ticks, return_index=True)
    energy = np.add.reduceat(captured.astype(float) ** 2, indices)
    active = bins[(bins >= 0) & (bins < length) & (energy >= STEP * 32**2)]
    gaps = np.diff(np.r_[-1, active, length]) > 1
    return 100 * (length - len(active)) / length, int(gaps.sum())


def visqol(reference, captured, matches, temp: Path, speech=False):
    """Return the MOS of matched audio joined without repeats, or None if it is too short."""
    spans = []
    for sample, pos in sorted(matches.items()):
        repeated = max(spans[-1][3] - pos, 0) if spans else 0
        if repeated and spans[-1][1] == sample:
            spans[-1][1::2] = sample + STEP, pos + STEP
        else:
            spans.append([sample + repeated, sample + STEP, pos + repeated, pos + STEP])
    aligned_ref, aligned_cap = [], []
    for first, last, start, end in spans:
        # A jitter buffer removes one whole pitch period, so cut the reference once too. Several
        # partial cuts would each land mid-period and click.
        half = (end - start) // 2
        aligned_ref += reference[first : first + half], reference[last - (end - start - half) : last]
        aligned_cap.append(captured[start:end])
    # ImagePatchCreator needs 45 windows of 80 ms at 20 ms intervals.
    if sum(map(len, aligned_ref)) < (80 + 44 * 20) * RATE // 1000:
        return None
    for name, chunks in (("ref.wav", aligned_ref), ("deg.wav", aligned_cap)):
        write_wav(temp / name, np.concatenate(chunks))
        if speech:
            # The speech model hears up to 8 kHz and expects 16 kHz input.
            full = (temp / name).rename(temp / f"full-{name}")
            subprocess.run(
                ["ffmpeg", "-v", "error", "-y", "-i", full, "-af", "aresample=16000:resampler=soxr", "-c:a", "pcm_s16le", temp / name],
                check=True,
            )
    subprocess.run(
        [
            "visqol",
            *(["--use_speech_mode"] if speech else []),
            "--reference_file",
            "ref.wav",
            "--degraded_file",
            "deg.wav",
            "--results_csv",
            "scores.csv",
        ],
        cwd=temp,
        check=True,
        stdout=subprocess.DEVNULL,
    )
    with (temp / "scores.csv").open() as results:
        (row,) = csv.DictReader(results)
        mos = float(row["moslqo"])
        if not 1 <= mos <= 5:
            raise ValueError("invalid ViSQOL MOS")
    return mos


def align(reference, captured, clock):
    """Match the whole reference, warmup included, and time each 10 ms interval."""
    if len(reference) < BLOCK or len(reference) % STEP:
        raise ValueError("reference must span at least 100 ms in whole 10 ms intervals")
    latency = [None] * (len(reference) // STEP)
    matches = locate(reference, captured, clock)
    for sample, pos in matches.items():
        latency[sample // STEP] = float(clock[pos] - sample / 48)
    return matches, latency


def score(reference, captured, clock, matches, latency, temp: Path, warmup_s=0):
    """Score aligned audio after warmup, retaining missing time in the denominator."""
    first = warmup_s * RATE // STEP
    received = [value for value in latency[first:] if value is not None]
    scored = {sample: pos for sample, pos in matches.items() if sample // STEP >= first}
    mos = visqol(reference, captured, scored, temp)
    silence, underruns = interruptions(captured, clock, latency, first)
    coverage = 100 * len(received) / (len(latency) - first)
    # A stall can push warmup samples past the window's nominal start.
    # Keep those samples out of the meters even when the stall counts as silence.
    warmup_end = max((pos + STEP for sample, pos in matches.items() if sample // STEP < first), default=0)
    region = playout_region(latency, clock, first, warmup_end=warmup_end)
    clean = cancel_matches(captured, reference, scored)
    playout = materialize_playout(clean[region], clock[region])
    return {
        **perceptual.score(captured[region], playout),
        "latency_ms": percentiles(received),
        "visqol_mos": mos,
        "audio_coverage_pct": coverage,
        "silence_pct": silence,
        "underruns": underruns,
    }


def measure(reference, captured, clock, temp: Path, warmup_s=0):
    """Align and score audio, returning the metrics and every interval's latency."""
    matches, latency = align(reference, captured, clock)
    return score(reference, captured, clock, matches, latency, temp, warmup_s), latency
