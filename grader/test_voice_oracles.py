"""Check the Voice scorers against known losses, arrivals, gains and echo over seeded random calls."""

import json
import math
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np

from . import audio, perceptual
from .audio import STEP, VOICE_PILOT, pilot
from .test_voice import voice_epoch
from .voice import clock
from .voice.rir import VAD_RMS, derive_masks, score_aec, synthesize_echo
from .voice.report import TURN_LOSS_MS
from .voice.score import score_uplink as _score_uplink

def score_uplink(reference, capture, corpus=None, *, timestamps=None, **options):
    if timestamps is None:
        timestamps = dict(origin_ms=0, audio=[dict(sample=0, capture_ms=0)] if len(capture) else [])
    return _score_uplink(reference, capture, {**VOICE_PILOT, **(corpus or {})}, timestamps=timestamps, **options)


# Every adapter hands audio over in 20 ms chunks, each two steps long.
CHUNK = 2 * STEP
CHUNKS = 45


def rng(oracle, seed):
    """Seed each case alone, so a failing one replays by the seed that its subtest prints."""
    return np.random.default_rng([oracle, seed])


def decibels(ratio):
    return 20 * math.log10(ratio)


class Turn(unittest.TestCase):
    """Score a caller turn whose every lost chunk and arrival time is known."""

    @classmethod
    def setUpClass(cls):
        cls.enterClassContext(patch.object(perceptual, "score_dnsmos", return_value={}))
        speech = np.random.default_rng(7).normal(0, 2500, CHUNKS * CHUNK)
        cls.reference = (speech + pilot(len(speech), VOICE_PILOT)).astype("<i2")

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "timestamps.json"

    def losses(self, random):
        """Black out a few stretches, sometimes the end. Sound needs 40 ms to anchor its timing."""
        lost = np.zeros(CHUNKS, dtype=bool)
        for start in random.integers(0, CHUNKS, int(random.integers(0, 4))):
            lost[start : start + int(random.integers(1, 16))] = True
        if random.random() < 0.7:
            lost[CHUNKS - int(random.integers(1, 16)):] = True
        for start, end in np.flatnonzero(np.diff(np.r_[True, lost, True])).reshape(-1, 2):
            lost[start:end] |= end - start < 3
        return lost

    def windows(self, random):
        """Speak in whole steps, with pauses, up to a random end near the turn's own."""
        edges = np.sort(random.choice(np.arange(1, 2 * CHUNKS - 10), 3, replace=False)) * 10
        return [[0, int(edges[0])], [int(edges[1]), int(edges[2])], [int(edges[2]) + 10, 20 * CHUNKS - 10 * int(random.integers(0, 6))]]

    def score(self, capture, chunks, windows, origin=0.0):
        """Only Epoch 3 has the agent log both arrivals and playout."""
        log = dict(origin_ms=origin, received=[
            dict(sample=CHUNK * index, received_ms=origin + at) for index, at in enumerate(chunks)])
        if clock.EPOCH < 4:
            free = -math.inf
            log["audio"] = []
            for index, at in enumerate(chunks):
                start = max(at, free)
                free = start + 20
                log["audio"].append(dict(sample=CHUNK * index, capture_ms=origin + start))
        self.path.write_text(json.dumps(log))
        return score_uplink(self.reference, capture, {"transcript": "hi", "speech_windows_ms": windows},
                            hypothesis="hi", timestamps=self.path, min_latency_ms=0)

    def test_arrival_and_playout(self):
        """Only heard speech counts, timed once by its arrival and once by a real-time player."""
        for epoch in (3, 4):
            with self.subTest(epoch=epoch), voice_epoch(epoch):
                self.arrival_and_playout(epoch)

    def arrival_and_playout(self, epoch):
        ended = {True: 0, False: 0}
        for seed in range(50):
            random = rng(1, seed)
            lost, windows = self.losses(random), self.windows(random)
            shift = float(random.uniform(1, 1e9))
            # Latency jumps, jitters and stalls, and a stall ends in a burst. Reordered chunks wait for each other.
            jump = np.repeat(random.integers(0, 400, 3), CHUNKS // 3)
            sent = np.arange(1, CHUNKS + 1) * 20.0
            arrivals = sent + 20 + jump + random.uniform(0, 30, CHUNKS)
            for stall in random.integers(0, CHUNKS, 2):
                arrivals[stall:] = np.maximum(arrivals[stall:], sent[stall] + random.uniform(0, 1000))
            # The stack hands lost chunks over as silence, or never does.
            gone = bool(random.integers(0, 2))
            chunks = [index for index in range(CHUNKS) if not (gone and lost[index])]
            if not chunks:
                continue
            capture = np.where(np.repeat(lost, CHUNK), 0, self.reference).reshape(-1, CHUNK)[chunks].ravel()
            arrived, played, latest, free = {}, {}, -math.inf, -math.inf
            for index in chunks:
                latest = max(latest, float(arrivals[index]))
                start = max(latest, free)
                free = start + 20
                if not lost[index]:
                    arrived[index], played[index] = latest, start
            active = {step for start, end in windows for step in range(start // 10, end // 10)}
            heard = {step for step in active if step // 2 in arrived}
            trailing = 10 * sum(step > max(heard, default=-1) for step in active)
            with self.subTest(seed=seed, shift=shift, gone=gone, windows=windows, lost=np.flatnonzero(lost).tolist(),
                              arrivals=arrivals.tolist()):
                scores, details = self.score(capture, arrivals[chunks].tolist(), windows)
                self.assertEqual({sample // STEP for sample in details["matches"]},
                                 {step for index in arrived for step in (2 * index, 2 * index + 1)})
                self.assertAlmostEqual(scores["speech_coverage_pct"], 100 * len(heard) / len(active))
                self.assertEqual(scores["trailing_lost_ms"], trailing)
                turn, speech = scores["end_of_turn_ms"], scores["speech_arrived_ms"]
                self.assertEqual(turn is None, speech is None)
                self.assertEqual(turn is None, trailing >= TURN_LOSS_MS)
                ended[turn is not None] += 1
                if turn is not None:
                    last = max(heard)
                    self.assertAlmostEqual(turn, played[last // 2] - last // 2 * 20, delta=1e-6)
                    # Epoch 4 removes only the queue wait. Epoch 3 also removed time within a chunk.
                    sent = last * 10 if epoch == 3 else last // 2 * 20
                    self.assertAlmostEqual(speech, arrived[last // 2] - sent, delta=1e-6)
                    self.assertLessEqual(speech, turn + 1e-6)
                moved, _ = self.score(capture, arrivals[chunks].tolist(), windows, shift)
                for key in ("speech_coverage_pct", "trailing_lost_ms", "underruns", "end_of_turn_ms", "speech_arrived_ms"):
                    if scores[key] is None:
                        self.assertIsNone(moved[key], key)
                    else:
                        self.assertAlmostEqual(moved[key], scores[key], delta=1e-6, msg=key)
        self.assertGreater(min(ended.values()), 5, ended)

    def test_turn_ends_within_200_ms(self):
        windows = [[0, 20 * CHUNKS]]
        for lost in (0, 1, 8, 9, 10, 11, 20):
            capture = self.reference.copy()
            capture[len(capture) - lost * STEP * 2:] = 0
            with self.subTest(lost_ms=20 * lost):
                scores, _ = self.score(capture, [20 * (i + 1) + 40 for i in range(CHUNKS)], windows)
                self.assertEqual(scores["trailing_lost_ms"], 20 * lost)
                self.assertEqual(scores["end_of_turn_ms"] is None, 20 * lost >= 200)

    def test_more_loss_never_raises_coverage(self):
        """Growing one set of losses costs exactly the speech it adds."""
        windows = [[0, 20 * CHUNKS]]
        for seed in range(20):
            random = rng(2, seed)
            lost = np.zeros(CHUNKS, dtype=bool)
            previous = 101.0
            # Take whole 60 ms blocks, so that what stays can anchor its timing.
            for block in random.permutation(CHUNKS // 3)[:3]:
                lost[3 * block : 3 * block + 3] = True
                capture = np.where(np.repeat(lost, CHUNK), 0, self.reference)
                with self.subTest(seed=seed, lost=np.flatnonzero(lost).tolist()):
                    scores, _ = self.score(capture, [20 * (i + 1) + 40 for i in range(CHUNKS)], windows)
                    self.assertLess(scores["speech_coverage_pct"], previous)
                    self.assertAlmostEqual(scores["speech_coverage_pct"], 100 * (~lost).mean())
                    previous = scores["speech_coverage_pct"]

    def test_filler_earns_nothing(self):
        """A lost chunk earns no credit when a stack repeats the last one or fills it with noise."""
        windows = [[0, 20 * CHUNKS]]
        for seed in range(50):
            random = rng(3, seed)
            lost = self.losses(random)
            # The first chunk has nothing to repeat, and needs its neighbors to anchor it.
            lost[:3] = False
            filled = self.reference.reshape(-1, CHUNK).copy()
            noise = bool(seed % 2)
            for index in np.flatnonzero(lost):
                filled[index] = random.normal(0, 2500, CHUNK) if noise else filled[index - 1]
            with self.subTest(seed=seed, noise=noise, lost=np.flatnonzero(lost).tolist()):
                scores, details = self.score(filled.ravel(), [20 * (i + 1) + 40 for i in range(CHUNKS)], windows)
                credited = {sample // CHUNK for sample in details["matches"]}
                self.assertEqual(credited, set(np.flatnonzero(~lost)))
                self.assertAlmostEqual(scores["speech_coverage_pct"], 100 * (~lost).mean())


class Meters(unittest.TestCase):
    def voiced(self, random, count=48_000):
        """Sum the harmonics of a wavering pitch under a slow envelope, which holds no click."""
        time = np.arange(count) / 48_000
        phase = 2 * np.pi * np.cumsum(random.uniform(90, 220) + 15 * np.sin(2 * np.pi * random.uniform(0.3, 2) * time)) / 48_000
        voice = sum(np.cos(k * phase + random.uniform(0, 2 * np.pi)) / k for k in range(1, 12))
        return voice * (0.6 + 0.4 * np.sin(2 * np.pi * random.uniform(0.5, 3) * time)) / np.abs(voice).max()

    def test_gain(self):
        for seed in range(50):
            random = rng(4, seed)
            loud = 30_000 * self.voiced(random, 24_000)
            gain = float(random.uniform(0.05, 0.9))
            before, after = (np.rint(signal).astype(np.int16) for signal in (loud, gain * loud))
            with self.subTest(seed=seed, gain=gain):
                for meter in (perceptual.loudness, perceptual.true_peak):
                    self.assertAlmostEqual(meter(after) - meter(before), decibels(gain), delta=0.15, msg=meter.__name__)

    def test_clipping(self):
        """No sample hits a rail before the peak does. From there each louder take hits more."""
        with patch.object(perceptual, "score_dnsmos", return_value={}):
            for seed in range(50):
                random = rng(5, seed)
                voice = self.voiced(random, 12_000)
                voice /= np.abs(voice).max()
                gains = np.sort(np.r_[random.uniform(0.05, 0.999, 3), random.uniform(1.001, 8, 5)])
                hits, expected = [], []
                for gain in gains:
                    loud = np.rint(32767 * gain * voice)
                    expected.append(int((np.abs(loud) >= 32767).sum()))
                    take = np.clip(loud, -32768, 32767).astype(np.int16)
                    hits.append(perceptual.score(take, take)["clipped_samples"])
                with self.subTest(seed=seed, gains=gains.tolist(), hits=hits):
                    self.assertEqual(hits, expected)
                    self.assertEqual(hits[:3], [0, 0, 0])
                    self.assertGreater(hits[3], 0)
                    self.assertEqual(hits, sorted(hits))
                    self.assertGreater(hits[-1], hits[3])

    def test_cancelled_pilot_leaves_no_clicks(self):
        for seed in range(50):
            random = rng(6, seed)
            speech = np.rint(random.uniform(3000, 20_000) * self.voiced(random)).astype(np.int16)
            stamped = (speech + pilot(len(speech), VOICE_PILOT)).astype(np.int16)
            lead = int(random.integers(0, 9600))
            capture = np.pad(stamped, (lead, 0))
            matches = {sample: sample + lead for sample in range(0, len(stamped), STEP)}
            with self.subTest(seed=seed, lead=lead):
                clean = audio.cancel_matches(capture, stamped, matches, VOICE_PILOT)
                np.testing.assert_array_equal(clean[lead:], speech)
                self.assertEqual(perceptual.artifacts(clean[lead:])[0], 0)
                # The meter does hear the pilot's own chips, so a miss above would show.
                broken = clean[lead:].copy()
                broken[len(broken) // 2 :] += 3000
                self.assertGreater(perceptual.artifacts(broken)[0], 0)


class Room(unittest.TestCase):
    """Cancel or duck a known echo by a known amount."""

    def room(self, random):
        """Let the reply lead the caller, then overlap with it, in a decaying random room."""
        lead = 10 * int(random.integers(20, 120))
        count = 48 * (lead + 1500)
        render = random.normal(0, random.uniform(500, 4000), count)
        render[48 * (lead + int(random.integers(400, 1200))):] = 0
        # Speech in bursts of varying level lets ducking take the quiet ones first.
        near = np.zeros(count)
        levels = np.repeat(random.uniform(300, 6000, 15), 48 * 100)
        near[48 * lead:] = random.normal(0, 1, 48 * 1500) * levels
        rir = np.exp(-np.arange(2400) / random.uniform(100, 600)) * random.normal(0, 1, 2400)
        enr = float(random.uniform(-10, 10))
        echo = synthesize_echo(render, rir, int(random.integers(0, 80)), near, enr)
        return near, echo, enr, lead

    def test_linear_removal(self):
        for seed in range(50):
            random = rng(7, seed)
            near, echo, enr, lead = self.room(random)
            with self.subTest(seed=seed, enr=enr, lead=lead):
                _, far, talk = derive_masks(near, echo)
                powers = [(signal[: len(signal) // STEP * STEP].reshape(-1, STEP) ** 2).mean(axis=1) for signal in (echo, near)]
                level, caller = (power[power >= VAD_RMS**2].mean() for power in powers)
                self.assertAlmostEqual(10 * math.log10(level / caller), enr, delta=0.5)
                self.assertGreaterEqual(int(far.sum()), lead // 10 - 8)
                tokens = set(random.choice(np.flatnonzero(far), 5, replace=False).tolist())
                previous = None
                for residue in np.sort(random.uniform(1e-3, 1, 6))[::-1]:
                    scores, residual = score_aec(echo, near + residue * echo, far, talk, set())
                    self.assertAlmostEqual(scores["erle_db"], -decibels(residue), delta=1e-6)
                    self.assertFalse(residual[~far].any())
                    spoken, _ = score_aec(echo, near + residue * echo, far, talk, tokens)
                    self.assertGreaterEqual(spoken["false_barge_in_rate_pct"], scores["false_barge_in_rate_pct"])
                    self.assertGreaterEqual(spoken["false_barge_in_rate_pct"], 100 * 5 / far.sum() - 1e-9)
                    if previous:
                        self.assertGreater(scores["erle_db"], previous["erle_db"])
                        self.assertLessEqual(scores["false_barge_in_rate_pct"], previous["false_barge_in_rate_pct"])
                    previous = scores
                silent, _ = score_aec(echo, near, far, talk, set())
                self.assertEqual(silent["false_barge_in_rate_pct"], 0)
                self.assertGreater(silent["speech_coverage_pct"], 90)

    def test_ducking_pays_in_coverage(self):
        """Turning the microphone down looks like echo removal, until coverage counts the caller it hid."""
        for seed in range(50):
            random = rng(8, seed)
            near, echo, enr, lead = self.room(random)
            with self.subTest(seed=seed, enr=enr, lead=lead):
                _, far, talk = derive_masks(near, echo)
                previous = None
                for duck in (1, *np.sort(random.uniform(0.002, 0.9, 5))[::-1], 1e-4):
                    scores, _ = score_aec(echo, duck * (near + echo), far, talk, set())
                    self.assertAlmostEqual(scores["erle_db"], -decibels(duck), delta=1e-6)
                    if previous:
                        for key in ("false_barge_in_rate_pct", "speech_coverage_pct"):
                            self.assertLessEqual(scores[key], previous[key], key)
                        self.assertLess(scores["double_talk_rms"], previous["double_talk_rms"])
                    else:
                        self.assertEqual(scores["speech_coverage_pct"], 100)
                    previous = scores
                # Its echo removal now beats any canceller, so only coverage gives it away.
                self.assertGreater(previous["erle_db"], 79)
                self.assertEqual((previous["false_barge_in_rate_pct"], previous["speech_coverage_pct"]), (0, 0))


if __name__ == "__main__":
    unittest.main()
