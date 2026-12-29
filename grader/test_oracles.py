"""Check the A/V scorers against independent models over seeded random schedules.

Reference video times are whole ticks of 1/3 ms, where a 30 fps frame lasts exactly 100. The models
paint them on integer timelines, so they share neither formulas nor rounding with the scorers.
"""

import json
import tempfile
import unittest
from fractions import Fraction
from pathlib import Path
from unittest.mock import patch

import numpy as np

from . import audio, perceptual, video
from .grade import clocks, startup
from .y4m import FPS, FRAME_MS, STRIP, barcode, decode

FRAME = 100
SECOND = 3000
# Three frames, or one frame and 150 ms: 183 1/3 ms.
FREEZE = max(3 * FRAME, FRAME + 450)
FULL = 1280, 720
SIZES = FULL, (640, 360), (320, 180)


def rng(oracle, seed):
    """Seed each case alone, so a failing one replays by the seed that its subtest prints."""
    return np.random.default_rng([oracle, seed])


def percentile(values, rank):
    """Interpolate linearly between the two nearest ranks."""
    values = sorted(values)
    low, part = divmod(rank * (len(values) - 1), 100)
    return values[low] + (values[min(low + 1, len(values) - 1)] - values[low]) * part / 100


class Strips:
    """A capture of only the stamped strip, with frame None corrupted. It decodes like the full picture."""

    width, height = 320, 180

    def __init__(self, ids, bits=None):
        self.ids, self.bits = ids, bits

    def __len__(self):
        return len(self.ids)

    def __getitem__(self, index):
        frame = self.ids[index]
        rows = np.frombuffer(barcode(frame or 0, self.width), np.uint8).reshape(STRIP, self.width)[::4].copy()
        if frame is None:
            # Invert one bit in every copy, which the CRC always detects.
            bit = 0 if self.bits is None else int(self.bits[index])
            columns = np.arange(self.width) * 80 // self.width % 16 == bit % 16
            band = slice(None, 4) if bit < 16 else slice(4, None)
            rows[band, columns] = 251 - rows[band, columns]
        return rows.ravel()


def schedule(random, frames, warmup):
    """Show frames at random delays with drops, repeats, corrupted barcodes and stalls."""
    shown, newest, delay = [], -1, int(random.integers(0, 600))
    calm = random.random() < 0.3
    at = delay + (0 if calm else int(random.integers(0, 3)) * int(random.integers(0, SECOND)))
    boundary = warmup * SECOND
    stalled = False
    while newest < frames - 1:
        size = SIZES[random.choice(3, p=(0.8, 0.1, 0.1))]
        kind = random.random()
        frame = min((at - delay) // FRAME, frames - 1)
        if kind < 0.05:
            shown.append((at, None, size))
        elif frame <= newest or kind < 0.1:
            shown.append((at, max(newest - int(random.integers(0, 3)), 0) if newest >= 0 else None, size))
        else:
            newest = frame if kind < 0.7 else min(newest + 1, frame)
            shown.append((at, newest, size))
        gap = FRAME + int(random.integers(-40, 41))
        if random.random() < 0.05:
            gap = FREEZE - 1 if calm else FREEZE + int(random.integers(-1, 2))
        elif not calm and random.random() < 0.03:
            gap = int(random.integers(FREEZE, SECOND))
        if warmup and not calm and not stalled and at < boundary <= at + SECOND // 3:
            stalled, gap = True, boundary - at + int(random.integers(1, SECOND))
        if not calm and random.random() < 0.1:
            delay = int(random.integers(0, 900))
        at += gap
        if at > (frames + 60) * FRAME:
            break
    return shown


def model(shown, frames, warmup):
    """Score a schedule by painting its frozen ticks."""
    first, boundary = warmup * FPS, warmup * SECOND
    fresh, newest, steady, scored = [], -1, False, []
    for index, (at, frame, size) in enumerate(shown):
        steady = steady or frame is not None and frame >= first
        if frame >= first if frame is not None else steady or at >= boundary:
            scored.append((at, frame, size))
        if frame is not None and frame > newest:
            newest = frame
            fresh.append((at, frame, size))
    delays = [at - frame * FRAME for at, frame, _ in fresh]
    new = [(at, frame, size) for at, frame, size in fresh if frame >= first]
    if not fresh:
        start, end = boundary, frames * FRAME
    else:
        opening = next((delay for delay, entry in zip(delays, fresh) if entry[1] >= first), delays[-1])
        if warmup:
            before = [delay for delay, entry in zip(delays, fresh) if entry[0] <= boundary]
            opening = min(opening, before[-1] if before else 0)
        start, end = boundary + opening, frames * FRAME + delays[-1]
    due = [at for at, *_ in fresh]
    if not due or due[0] > start:
        due.insert(0, start - FRAME)
    frozen = np.zeros(max(end, *due) + 1, dtype=bool)
    for before, after in zip(due, [*due[1:], end]):
        if after - before >= FREEZE:
            frozen[before + FRAME : after] = True
    frozen[:start] = False
    edges = np.flatnonzero(np.diff(np.r_[False, frozen, False]))
    gaps = [abs(b[0] - a[0] - FRAME) / 3 for a, b in zip(new, new[1:])]
    lags = [(at - frame * FRAME) / 3 for at, frame, _ in new]
    histogram = {}
    for _, _, (width, height) in scored:
        histogram[f"{width}x{height}"] = histogram.get(f"{width}x{height}", 0) + 1
    return {
        "latency_ms": {f"p{rank}": percentile(lags, rank) for rank in (50, 95, 99)} if new else None,
        "frames_received_pct": 100 * len(new) / (frames - first),
        "freeze_pct": 100 * np.count_nonzero(frozen) / (end - start),
        "max_freeze_ms": max(edges[1::2] - edges[::2], default=0) / 3,
        "cadence_jitter_ms": percentile(gaps, 95) if gaps else None,
        "unreadable_frames": sum(frame is None for _, frame, _ in scored),
        "effective_fps": len(new) * SECOND / max(end - start, (frames - first) * FRAME),
        "resolution_histogram": histogram,
    }


class Oracle(unittest.TestCase):
    def setUp(self):
        # These models cover timing. Goldens cover the perceptual backends.
        for target, name in ((video, "vmaf"), (audio, "visqol")):
            self.enterContext(patch.object(target, name, return_value=None))
        self.enterContext(patch.object(perceptual, "score_dnsmos", return_value={}))
        self.reference = Strips(range(90))

    def close(self, actual, expected, tolerance=1e-6):
        """Compare nested scores, treating null as a value of its own."""
        if isinstance(expected, dict):
            self.assertEqual(actual.keys(), expected.keys())
            for key, value in expected.items():
                with self.subTest(key=key):
                    self.close(actual[key], value, tolerance)
        elif expected is None or actual is None:
            self.assertIs(actual, expected)
        else:
            self.assertAlmostEqual(actual, expected, delta=tolerance)

    def picture(self, shown, latency, warmup=0, bits=None, **steps):
        capture = Strips([frame for _, frame, _ in shown], bits)
        rows = video.timeline(self.reference, capture, [video.Presentation(at / 3, *size) for at, _, size in shown],
                              latency, warmup)
        scores, sync = video.measure(self.reference, capture, rows, None, warmup, **steps)
        self.assertIsNone(scores.pop("vmaf"))
        return scores, sync, rows


class Picture(Oracle):
    def test_strips_decode(self):
        for bit in range(32):
            self.assertIsNone(decode(Strips([None], [bit]), 0))
        for frame in (0, 1, 89, 65535):
            self.assertEqual(decode(Strips([frame]), 0), frame)

    def test_presentation(self):
        seen = dict.fromkeys(("frozen", "smooth", "lost", "unreadable", "at threshold", "below threshold"), 0)
        for seed in range(200):
            random = rng(1, seed)
            warmup = seed % 3
            shown = schedule(random, 90, warmup)
            with self.subTest(seed=seed, warmup=warmup, shown=shown):
                actual, _, _ = self.picture(shown, [None] * 300, warmup, random.integers(0, 32, len(shown)))
                expected = model(shown, 90, warmup)
                self.close(actual, expected)
                self.assertLessEqual(actual["effective_fps"], 30 + 1e-9)
                self.assertTrue(0 <= actual["freeze_pct"] <= 100)
                if lag := actual["latency_ms"]:
                    self.assertTrue(lag["p50"] <= lag["p95"] <= lag["p99"])
            changes = [at for at, frame, _ in shown if frame is not None]
            seen["frozen"] += expected["max_freeze_ms"] > 0
            seen["smooth"] += expected["max_freeze_ms"] == 0
            seen["lost"] += expected["frames_received_pct"] < 100
            seen["unreadable"] += expected["unreadable_frames"] > 0
            seen["at threshold"] += FREEZE in np.diff(changes)
            seen["below threshold"] += FREEZE - 1 in np.diff(changes)
        # A generator that stops reaching a case would pass without testing it.
        self.assertGreater(min(seen.values()), 10, seen)

    def test_lip_sync(self):
        steps = np.arange(300) * 10
        for seed in range(100):
            random = rng(2, seed)
            shown = schedule(random, 90, 0)
            lag = np.repeat(random.uniform(0, 300, 30), 10) + random.uniform(-20, 20, 300)
            latency = [None if lost else float(value) for value, lost in zip(lag, random.random(300) < 0.1)]
            with self.subTest(seed=seed, shown=shown, latency=latency):
                _, sync, rows = self.picture(shown, latency, 0, random.integers(0, 32, len(shown)))
                offsets = []
                for (at, frame, _), row in zip(shown, rows, strict=True):
                    expected = None
                    if frame is not None:
                        due = frame * FRAME / 3
                        near = [step for step in range(300) if abs(step * 10 - due) < 10 - 1e-9]
                        if all(latency[step] is not None for step in near):
                            heard = np.interp(due, steps[near], [latency[step] for step in near])
                        else:
                            heard = latency[min(near, key=lambda step: abs(step * 10 - due))]
                        if heard is not None:
                            expected = heard - (at - frame * FRAME) / 3
                    self.close(row["lip_sync_ms"], expected)
                    if row["fresh"] and expected is not None:
                        offsets.append(expected)
                self.assertGreater(len(offsets), 0)
                lip = sync["lip_sync_ms"]
                self.close(lip, {**{f"p{rank:02}": percentile(offsets, rank) for rank in (5, 50, 95, 99)},
                                 "abs_p95": percentile(map(abs, offsets), 95)})
                self.assertTrue(lip["p05"] <= lip["p50"] <= lip["p95"] <= lip["p99"])
                for limit in (10, 45):
                    self.close(sync[f"within_{limit}ms_pct"],
                               100 * sum(abs(value) <= limit for value in offsets) / len(offsets))
                self.assertLessEqual(sync["within_10ms_pct"], sync["within_45ms_pct"])

    def test_clock_origin(self):
        """Nothing about a capture may depend on when its host booted."""
        reference = Strips(range(60))
        speech = np.random.default_rng(7).normal(0, 2500, audio.RATE)
        speech = (speech + audio.pilot(len(speech), audio.AV_PILOT)).astype("<i2")
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "timestamps.json"
            for seed in range(50):
                random = rng(3, seed)
                warmup = seed % 2
                shown = schedule(random, 60, warmup)
                # Continuous jitter keeps every gap off the exact thresholds, where rounding may decide.
                times = np.array([at for at, *_ in shown]) / 3 + random.uniform(0.01, 0.3, len(shown))
                frames = [dict(capture_ms=at, width=size[0], height=size[1]) for at, (_, _, size) in zip(times, shown)]
                waits = random.exponential(4, 100) * (random.random(100) < 0.1) + random.uniform(0, 0.02, 100)
                # Only the first second has sound. Matching it twice per case takes most of this suite's time.
                blocks = [dict(sample=960 * i, capture_ms=20 * i + at) for i, at in enumerate(40 + np.cumsum(waits[:50]))]
                capture = Strips([frame for _, frame, _ in shown], random.integers(0, 32, len(shown)))
                results = []
                shift = float(random.uniform(1, 1e9))
                for origin in (0, shift):
                    def moved(entries):
                        return [{**entry, "capture_ms": float(entry["capture_ms"]) + origin} for entry in entries]
                    path.write_text(json.dumps(dict(origin_ms=origin, video=moved(frames), audio=moved(blocks))))
                    presented, clock = clocks(path, len(shown), len(speech))
                    _, latency = audio.align(speech, speech, clock)
                    rows = video.timeline(reference, capture, presented, latency + [None] * 100, warmup)
                    picture, sync = video.measure(reference, capture, rows, None, warmup,
                                                   drop_ms=400, recovery_ms=700)
                    heard = [value for value in latency if value is not None]
                    results.append(dict(startup=startup(rows, latency, warmup), video=picture, av_sync=sync,
                                        audio=video.percentiles(heard), lost=len(latency) - len(heard)))
                with self.subTest(seed=seed, shift=shift, video=frames, audio=blocks):
                    self.close(results[1], results[0])


class Recovery(Oracle):
    """A stream recovers at the first fresh frame that opens one good second holding 15 fresh frames."""

    def setUp(self):
        super().setUp()
        self.reference = Strips(range(240))

    def recover(self, shown, drop, back):
        return self.picture(shown, [None] * 800, drop_ms=drop / 3, recovery_ms=back / 3)[0]["recovery"]

    def limit(self, baseline):
        return percentile(baseline, 95) + 150 if baseline else None

    def untie(self, shown, drop):
        """Move delays off the exact latency limit, where a rounding error of the scorer may decide."""
        newest, baseline = -1, []
        for at, frame, _ in shown:
            if at < drop and frame is not None and frame > newest:
                newest = frame
                baseline.append(at - frame * FRAME)
        limit = self.limit(baseline)
        return [(at + (at >= drop and frame is not None and limit is not None and abs(at - frame * FRAME - limit) < 1e-6),
                 frame, size) for at, frame, size in shown]

    def test_known_instants(self):
        """Restore size and latency at chosen frames, and expect exactly those frames back."""
        for seed in range(100):
            random = rng(4, seed)
            drop, back = 60 * FRAME, int(random.integers(100, 120)) * FRAME + int(random.integers(1, FRAME))
            sharp, prompt = (int(frame) for frame in random.integers(back // FRAME + 1, 200, 2))
            base, extra = int(random.integers(60, 300)), int(random.integers(220, 900))
            stride = int(random.integers(1, 3))
            shown, last = [], -1
            for frame in range(0, 240):
                slow = drop <= frame * FRAME and frame < prompt
                # Half rate still holds 15 frames per second. A third would not.
                if slow and frame % stride and frame != sharp:
                    continue
                at = max(frame * FRAME + base + int(random.integers(0, 30)) + extra * slow, last + 2)
                shown.append((at, frame, FULL if frame * FRAME < drop or frame >= sharp else SIZES[1]))
                last = at
            shown = self.untie(shown, drop)
            at = {frame: at for at, frame, _ in shown}
            with self.subTest(seed=seed, sharp=sharp, prompt=prompt, shown=shown):
                actual = self.recover(shown, drop, back)
                self.close(actual["time_to_720p_ms"], (at[sharp] - back) / 3)
                # Frames right behind a drained queue arrive together, still over the limit.
                limit = self.limit([at[frame] - frame * FRAME for frame in at if at[frame] < drop])
                first = next(frame for frame in sorted(at) if frame >= prompt and at[frame] - frame * FRAME <= limit)
                self.close(actual["time_to_latency_ms"], (at[first] - back) / 3)

    def test_random_schedules(self):
        outcomes = {"never": 0, "at once": 0, "later": 0}
        for seed in range(100):
            random = rng(5, seed)
            drop, back = (int(value) for value in np.sort(random.choice(np.arange(1500, 15000), 2, replace=False)))
            until = back + int(random.integers(0, 15000)) if random.random() < 0.7 else 0
            shown, newest, delay, size = [], -1, 90, FULL
            at = 90
            while at < 240 * FRAME + 1000:
                bad = drop <= at < until
                if random.random() < (0.05 if bad else 0.003):
                    size = SIZES[random.integers(0, 3)]
                elif random.random() < 0.1:
                    size = FULL
                delay = int(random.integers(90, 700 if bad else 150))
                frame = int(np.clip((at - delay) // FRAME, 0, 239))
                if random.random() < 0.003:
                    shown.append((at, None, size))
                else:
                    shown.append((at, frame, size))
                    newest = max(newest, frame)
                at += int(random.integers(80, 300 if bad else 120))
            shown = self.untie(shown, drop)
            with self.subTest(seed=seed, drop=drop, back=back, shown=shown):
                actual = self.recover(shown, drop, back)
                expected = self.brute(shown, drop, back)
                self.close(actual, expected)
            for value in expected.values():
                outcomes["never" if value is None else "at once" if value == 0 else "later"] += 1
        self.assertGreater(min(outcomes.values()), 10, outcomes)

    def brute(self, shown, drop, back):
        """Test the whole second after every fresh frame on its own."""
        newest, rows = -1, []
        for at, frame, size in shown:
            fresh = frame is not None and frame > newest
            newest = max(newest, frame if fresh else newest)
            rows.append((at, fresh, None if frame is None else at - frame * FRAME, size))
        end = 240 * FRAME + [lag for _, fresh, lag, _ in rows if fresh][-1]
        limit = self.limit([lag for at, fresh, lag, _ in rows if fresh and at < drop])

        def recovered(good):
            opens = {}
            for at, fresh, *_ in rows:
                if fresh:
                    held = [row for row in rows if at <= row[0] < at + SECOND]
                    opens[at] = (at + SECOND <= end and sum(row[1] for row in held) >= 15 and all(map(good, held)))
            after = [at for at in opens if at >= back]
            before = [at for at in opens if at < back]
            # A good second that spans the step-up, continued by the next, never left.
            if before and opens[before[-1]] and before[-1] + SECOND > back and after and opens[after[0]]:
                return 0
            return next(((at - back) / 3 for at in after if opens[at]), None)

        return dict(time_to_720p_ms=recovered(lambda row: row[3] == FULL),
                    time_to_latency_ms=None if limit is None else
                    recovered(lambda row: not row[1] or row[2] <= limit))


class Sound(Oracle):
    @classmethod
    def setUpClass(cls):
        cls.steps = 100
        noise = np.random.default_rng(42).normal(0, 2500, cls.steps * audio.STEP)
        cls.speech = (noise + audio.pilot(len(noise), audio.AV_PILOT)).astype("<i2")

    def test_materialized_waits(self):
        """Only a wait of 2 ms or more becomes silence. Shorter ones never add up to one."""
        for seed in range(200):
            random = rng(6, seed)
            samples = random.integers(1, 30000, 4800).astype(np.int16)
            waits = np.zeros(4800, dtype=int)
            places = random.choice(np.arange(1, 4800), 60, replace=False)
            # 96 samples last exactly 2 ms.
            waits[places] = np.where(random.random(60) < 0.7, random.integers(90, 102, 60), random.integers(1, 2000, 60))
            clock = float(random.uniform(0, 1e5)) + (np.arange(4800) + np.cumsum(waits)) / 48
            with self.subTest(seed=seed, waits={int(at): int(waits[at]) for at in np.sort(places)}):
                expected = []
                for sample, wait in zip(samples.tolist(), waits.tolist()):
                    expected += [0] * (wait if wait >= 96 else 0) + [sample]
                np.testing.assert_array_equal(audio.materialize_playout(samples, clock), expected)

    def test_silence(self):
        """Pour every sample's energy onto one sample grid, then count its quiet 10 ms bins."""
        for seed in range(200):
            random = rng(7, seed)
            first = int(random.integers(0, 40))
            # Around the threshold of 32, a bin's total energy decides, not its peak.
            level = np.repeat(random.choice([0, 31, 32, 33, 1000], self.steps, p=(0.1, 0.1, 0.1, 0.1, 0.6)), audio.STEP)
            partial = np.repeat(random.random(self.steps) < 0.2, audio.STEP) & (np.arange(len(level)) % 480 < 240)
            captured = np.where(partial, 0, level).astype(np.int16)
            waits = np.zeros(self.steps, dtype=int)
            places = random.choice(np.arange(1, self.steps), 6, replace=False)
            waits[places] = random.integers(1, 9600, 6)
            transit = int(random.integers(0, 4800)) + np.cumsum(waits)
            times = np.arange(len(captured)) + np.repeat(transit, audio.STEP)
            lost = random.random(self.steps) < 0.1
            latency = [None if gone else ticks / 48 for ticks, gone in zip(transit.tolist(), lost)]
            before = [int(transit[step]) for step in range(first)
                      if not lost[step] and step * 480 + transit[step] <= first * 480]
            known = [int(transit[step]) for step in range(first, self.steps) if not lost[step]]
            start = first * 480 + min([known[0], *before[-1:]])
            end = self.steps * 480 + known[-1]
            length = round(Fraction(end - start, 480))
            grid = np.zeros(max(times[-1] + 1, start + (length + 1) * 480), dtype=np.int64)
            grid[times] = captured.astype(np.int64) ** 2
            quiet = grid[start : start + length * 480].reshape(-1, 480).sum(axis=1) < 480 * 32**2
            with self.subTest(seed=seed, first=first, transit=transit.tolist(), lost=np.flatnonzero(lost).tolist()):
                silence, underruns = audio.interruptions(captured, times / 48, latency, first)
                self.assertAlmostEqual(silence, 100 * quiet.mean(), delta=1e-6)
                self.assertEqual(underruns, np.count_nonzero(np.diff(np.r_[False, quiet].astype(int)) == 1))

    @unittest.expectedFailure  # https://github.com/moq-dev/bench/issues/302
    def test_exact_wait_splits_its_step(self):
        """A 2 ms wait inserts silence, so it must also cost the step it splits, whatever the clock reads."""
        for start in range(100):
            clock = start + np.arange(audio.STEP) / 48
            clock[240:] = start + 7 + np.arange(240) / 48
            self.assertGreater(len(audio.materialize_playout(np.ones(audio.STEP), clock)), audio.STEP)
            self.assertFalse(audio.unbroken(clock, 0), start)

    def test_coverage(self):
        """Credit each step that played whole, at its own transit time, and no other."""
        size = len(self.speech)
        for seed in range(50):
            random = rng(8, seed)
            lost = np.zeros(self.steps, dtype=bool)
            for start in random.integers(0, self.steps, 3):
                lost[start : start + int(random.integers(1, 20))] = True
            # Sound has to run for 40 ms to anchor its timing, so leave no shorter run between losses.
            edges = np.flatnonzero(np.diff(np.r_[True, lost, True]))
            for start, end in edges.reshape(-1, 2):
                lost[start:end] |= end - start < 5
            captured = np.where(np.repeat(lost, audio.STEP), 0, self.speech).astype(np.int16)
            waits = np.zeros(size, dtype=int)
            places = random.choice(np.arange(1, size), 10, replace=False)
            waits[places] = np.where(random.random(10) < 0.7, random.choice([90, 94, 95, 97, 101], 10), random.integers(100, 9600, 10))
            # A packet may also be cut out, with playout waiting for exactly as long.
            cut = np.zeros(self.steps, dtype=bool)
            for step in random.permutation(np.arange(5, self.steps - 5)):
                near = slice(step - 5, step + 6)
                cut[step] = cut.sum() < 4 and not (lost | cut)[near].any()
            keep = np.repeat(~cut, audio.STEP)
            times = np.arange(size) + int(random.integers(0, 9600)) + np.cumsum(waits)
            expected = []
            for step in range(self.steps):
                span = slice(step * audio.STEP, (step + 1) * audio.STEP)
                # A wait before the first sample delays the step without splitting it.
                split = int(waits[span][1:].sum()) >= 96
                heard = keep[span.start] and not lost[step] and not split
                expected.append((times[span.start] - span.start) / 48 if heard else None)
            with self.subTest(seed=seed, lost=np.flatnonzero(lost).tolist(), cut=np.flatnonzero(cut).tolist(),
                              waits={int(at): int(waits[at]) for at in np.sort(places)}):
                scores, latency = audio.measure(self.speech, captured[keep], times[keep] / 48, None)
                self.assertEqual([value is None for value in latency], [value is None for value in expected])
                self.close(dict(enumerate(latency)), dict(enumerate(expected)))
                heard = [value for value in expected if value is not None]
                self.assertAlmostEqual(scores["audio_coverage_pct"], 100 * len(heard) / self.steps)
                self.close(scores["latency_ms"], {f"p{rank}": percentile(heard, rank) for rank in (50, 95, 99)})


if __name__ == "__main__":
    unittest.main()
