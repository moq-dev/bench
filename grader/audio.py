"""Locate speech in captured PCM independently of the video clock."""

import csv
import subprocess
import wave
from pathlib import Path

import numpy as np

from .report import percentiles

RATE = 48_000
BLOCK = RATE // 10
STEP = RATE // 100


def read_wav(path: Path) -> np.ndarray:
    """Require exactly the PCM format used by the full-band model."""
    with wave.open(str(path), "rb") as file:
        if (file.getframerate(), file.getnchannels(), file.getsampwidth()) != (RATE, 1, 2):
            raise ValueError("expected 48 kHz mono PCM16 WAV")
        count = file.getnframes()
        samples = np.frombuffer(file.readframes(count), dtype="<i2")
        if not count or len(samples) != count:
            raise ValueError("empty or truncated WAV")
        return samples


def write_wav(path: Path, samples: np.ndarray):
    """Write 48 kHz mono PCM16."""
    with wave.open(str(path), "wb") as file:
        file.setparams((1, 2, RATE, 0, "NONE", ""))
        file.writeframes(samples.astype("<i2").tobytes())


def locate(reference, captured):
    """Find each 100 ms anchor by normalized cross-correlation at 6 kHz."""
    # Zero padding lets a clipped first/last anchor still establish timing.
    padded = np.pad(captured.astype(float), (BLOCK, BLOCK + (-len(captured) % 8)))
    signal = padded.reshape(-1, 8).mean(axis=1)
    width = BLOCK // 8
    size = 1 << (len(signal) + width - 1).bit_length()
    spectrum = np.fft.rfft(signal, size)
    energy = np.cumsum(np.r_[0, signal**2])
    norm = np.sqrt(np.maximum(energy[width:] - energy[:-width], 1))
    matches = []
    for start in range(0, len(reference), BLOCK):
        anchor = reference[start : start + BLOCK].reshape(-1, 8).mean(axis=1)
        product = spectrum * np.fft.rfft(anchor[::-1], size)
        corr = np.fft.irfft(product, size)[width - 1 : len(signal)]
        scores = corr / (norm * np.linalg.norm(anchor))
        peak = int(scores.argmax())
        if scores[peak] < 0.5:
            continue
        # Refine the chip position at native sample precision.
        guess = peak * 8
        target = reference[start : start + BLOCK].astype(float)
        best = max(
            range(max(guess - 7, 0), min(guess + 8, len(padded) - BLOCK + 1)),
            key=lambda pos: np.dot(target, padded[pos : pos + BLOCK]),
        )
        matches.append((start, best - BLOCK, float(scores[peak])))

    # A repeated phrase can match across a dropout. Choose the highest total
    # correlation in playback order, never crediting the same PCM twice.
    paths = [(0, 0.0, {})]
    for start, pos, score in matches:
        _, total, path = max(
            (item for item in paths if item[0] <= pos or not item[2]), key=lambda item: item[1]
        )
        paths.append((pos + BLOCK, total + score, {**path, start: pos}))
    return max(paths, key=lambda item: item[1])[2]


def interruptions(captured, clock, start, expected):
    """Count quiet or missing playout intervals independently of correlation."""
    ticks = np.rint((clock - start) * 48).astype(np.int64) // STEP
    # Ignore startup padding, retain gaps, and charge for a missing tail.
    length = max(expected, round((clock[-1] - start + 1 / 48) / 10))
    bins, indices = np.unique(ticks, return_index=True)
    energy = np.add.reduceat(captured.astype(float) ** 2, indices)
    active = bins[(bins >= 0) & (bins < length) & (energy >= STEP * 32**2)]
    gaps = np.diff(np.r_[-1, active, length]) > 1
    return 100 * (length - len(active)) / length, int(gaps.sum())


def measure(reference, captured, clock, temp: Path):
    """Score only aligned audio, retaining missing time in the denominator."""
    if len(reference) % BLOCK:
        raise ValueError("reference must span whole 100 ms intervals")
    aligned_ref, aligned_cap = [], []
    latency = []
    matches = locate(reference, captured)
    for start in range(0, len(reference), BLOCK):
        match = matches.get(start)
        for offset in range(0, BLOCK, STEP):
            sample = start + offset
            pos = match + offset if match is not None else -1
            if pos < 0 or pos + STEP > len(captured):
                latency.append(None)
                continue
            chunk = captured[pos : pos + STEP]
            if np.mean(chunk.astype(float) ** 2) < 32**2:
                latency.append(None)
                continue
            latency.append(float(clock[pos] - sample / 48))
            aligned_ref.append(reference[sample : sample + STEP])
            aligned_cap.append(chunk)

    received = [value for value in latency if value is not None]
    mos = None
    # ImagePatchCreator needs 45 windows of 80 ms at 20 ms intervals.
    if len(received) * 10 >= 80 + 44 * 20:
        write_wav(temp / "ref.wav", np.concatenate(aligned_ref))
        write_wav(temp / "deg.wav", np.concatenate(aligned_cap))
        subprocess.run(
            [
                "visqol",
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

    silence, underruns = interruptions(
        captured, clock, received[0] if received else clock[0], len(latency)
    )
    coverage = 100 * len(received) / len(latency)
    return {
        "latency_ms": percentiles(received),
        "visqol_mos": mos,
        "audio_coverage_pct": coverage,
        "silence_pct": silence,
        "underruns": underruns,
    }, latency
