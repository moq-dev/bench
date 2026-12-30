"""Locate speech in captured PCM independently of the video clock."""

import csv
import math
import subprocess
import wave
from pathlib import Path

import numpy as np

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
AV_PILOT = dict(pilot_seed=1, pilot_amplitude=400, pilot_chip_samples=8, pilot_chip_rate_hz=6000)
VOICE_PILOT = AV_PILOT.copy()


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


def unbroken(clock, position, *, round_wait: bool = False):
    """Return whether the 10 ms step at each position plays without a stall. Both suites use this rule."""
    wait = clock[position + STEP - 1] - clock[position] - (STEP - 1) * 1000 / RATE
    if round_wait:
        wait = np.round(wait, 6)
    return wait < MAX_WAIT_MS


def similarity(reference, chunk):
    """Correlate two spans, or return zero when the captured one is silent."""
    norm = np.linalg.norm(chunk)
    if norm < 32 * np.sqrt(len(chunk)):
        return 0.0
    return np.dot(reference, chunk) / (max(np.linalg.norm(reference), 1) * norm)


def pilot(samples, corpus):
    """Generate only the pilot specified by the stamped fixture."""
    if not isinstance(corpus, dict):
        raise ValueError("missing pilot configuration")
    seed, amplitude = corpus.get("pilot_seed"), corpus.get("pilot_amplitude")
    if type(seed) is not int or type(amplitude) is not int:
        raise ValueError("missing or invalid pilot seed or amplitude")
    if seed < 0 or not 0 < amplitude <= 32767:
        raise ValueError("unsupported pilot configuration")
    chip_value, rate = corpus.get("pilot_chip_samples"), corpus.get("pilot_chip_rate_hz")
    if chip_value is None and rate is None:
        raise ValueError("missing pilot chip configuration")
    if chip_value is not None:
        if type(chip_value) is not int or chip_value <= 0 or (math.gcd(chip_value, 128) != 1 and chip_value != 8):
            raise ValueError("invalid pilot chip length")
        chip = chip_value
    else:
        if type(rate) not in (int, float) or not math.isfinite(rate) or rate <= 0:
            raise ValueError("invalid pilot chip rate")
        chip = round(RATE / rate)
        if chip <= 0 or not math.isclose(RATE / chip, rate, rel_tol=0, abs_tol=1e-9):
            raise ValueError("unsupported pilot chip rate")
    if rate is not None and (type(rate) not in (int, float) or not math.isfinite(rate) or rate <= 0
                               or not math.isclose(RATE / chip, rate, rel_tol=0, abs_tol=1e-9)):
        raise ValueError("pilot chip length and rate disagree")
    return np.random.default_rng(seed).choice([-amplitude, amplitude], (samples + chip - 1) // chip).repeat(chip)[:samples]


def cancel_matches(capture, reference, matches, corpus, *, fit_gain=False):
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


def locate(reference, captured, clock, full_scan_blocks: int | None = None, *, round_wait: bool = False):
    """Track the stamped signal, checking pitch splices against speech without the pilot."""
    # Voice also depends on this module for PCM and playout primitives.
    from .voice.align import locate as track
    from .voice.clock import _unstamp

    return track(reference, _unstamp(reference, AV_PILOT), captured, clock, full_scan_blocks,
                 round_wait=round_wait) if len(captured) else {}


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


def align(reference, captured, clock, *, round_wait: bool = False):
    """Match the whole reference, warmup included, and time each 10 ms interval."""
    if len(reference) < BLOCK or len(reference) % STEP:
        raise ValueError("reference must span at least 100 ms in whole 10 ms intervals")
    latency = [None] * (len(reference) // STEP)
    matches = locate(reference, captured, clock, round_wait=round_wait)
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
    clean = cancel_matches(captured, reference, scored, AV_PILOT)
    playout = materialize_playout(clean[region], clock[region])
    return {
        **perceptual.score(captured[region], playout),
        "latency_ms": percentiles(received),
        "visqol_mos": mos,
        "audio_coverage_pct": coverage,
        "silence_pct": silence,
        "underruns": underruns,
    }


def measure(reference, captured, clock, temp: Path, warmup_s=0, *, round_wait: bool = False):
    """Align and score audio, returning the metrics and every interval's latency."""
    matches, latency = align(reference, captured, clock, round_wait=round_wait)
    return score(reference, captured, clock, matches, latency, temp, warmup_s), latency
