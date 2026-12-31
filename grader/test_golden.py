"""Deterministic media defects exercised through the production scorers."""

import filecmp
import hashlib
import io
import json
import os
import subprocess
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, HTTPServer
from itertools import repeat
from pathlib import Path
from unittest.mock import patch

import numpy as np
from PIL import Image

from . import audio, perceptual, video
from .grade import _round_wait, clocks, grade
from .report import percentiles, serialize
from .stamp import USER_AGENT, fetch, main as stamp_main, stamp
from .y4m import FRAME_MS, Stream, Video, decode
from runner import bundle
from runner.matrix import POLICY


def shown(times, size=(1280, 720)):
    return [video.Presentation(time, *size) for time in times]


def log_video(times, size=(1280, 720)):
    return [entry._asdict() for entry in shown(times, size)]


def upscaled(frame, width, height):
    """Pack a lower native layer onto the 720p canvas."""
    result, pos = [], 0
    for divisor in (1, 2, 2):
        size = 1280 // divisor, 720 // divisor
        plane = Image.frombytes("L", size, frame[pos : pos + size[0] * size[1]].tobytes())
        pos += size[0] * size[1]
        small = plane.resize((width // divisor, height // divisor), Image.Resampling.BILINEAR)
        result.append(small.resize(size, Image.Resampling.BILINEAR).tobytes())
    return b"".join(result)


def setUpModule():
    global POOL
    from .test_voice import workers

    POOL = workers()
    unittest.addModuleCleanup(POOL.terminate_workers)


def dropouts(seconds):
    """Return looped speech, a capture with a long pause and two lost packets, and its clock."""
    from .test_voice import spoken

    _, loop = spoken(5)
    count = seconds * audio.RATE
    stamped = np.resize(loop, count).astype(np.int16) + audio.pilot(count, audio.AV_PILOT)
    stamped = np.clip(stamped, -32768, 32767).astype(np.int16)
    capture = np.concatenate((stamped[:480_000], np.zeros(48_000, dtype=stamped.dtype), stamped[480_000:]))
    for start in (17 * 48_000 + 120, 31 * 48_000 + 360):
        capture[start : start + 2_400] = 0
    return stamped, capture, np.arange(len(capture)) / 48


def alignment_case(case):
    seconds, full_scan_blocks = case
    return audio.locate(*dropouts(seconds), full_scan_blocks=full_scan_blocks)


def sound(speech, pcm, warmup_s=0):
    # ViSQOL appends to an existing score file.
    with tempfile.TemporaryDirectory() as temp:
        return audio.measure(speech, pcm, 70 + np.arange(len(pcm)) / 48, Path(temp), warmup_s)


def waiting(speech, pcm, waits):
    """Match a capture whose clock waits by {sample: ms}. Return the lost steps and each step's latency."""
    clock = 70 + np.arange(len(pcm)) / 48
    for sample, ms in waits.items():
        clock[sample:] += ms
    _, latency = audio.align(speech, pcm, clock)
    return {step for step, value in enumerate(latency) if value is None}, latency


def ffmpeg(*args):
    subprocess.run(["ffmpeg", "-v", "error", *args], check=True)


class Recovery(unittest.TestCase):
    def test_round_wait_uses_capture_epoch(self):
        self.assertFalse(_round_wait(None))
        self.assertFalse(_round_wait(1))
        self.assertTrue(_round_wait(2))

    def test_tail(self):
        self.assertEqual(percentiles(list(range(101))), dict(p50=50, p95=95, p99=99))
        self.assertIsNone(percentiles([]))

    def test_sustained(self):
        rows = [dict(capture_ms=at, width=1280, height=720, latency_ms=50, fresh=True) for at in range(0, 5000, 50)]

        def check(size, delay, end=5000):
            self.assertEqual(video.recovery(rows, 1000, 2010, end),
                             dict(time_to_720p_ms=size, time_to_latency_ms=delay))

        check(0, 0)
        gap = [row for row in rows if row["capture_ms"] < 1100 or row["capture_ms"] >= 2200]
        self.assertEqual(video.recovery(gap, 1000, 2010, 5000), dict(time_to_720p_ms=190, time_to_latency_ms=190))
        for row in rows:
            if 1000 <= row["capture_ms"] < 2500:
                row.update(width=640, height=360)
            if 1000 <= row["capture_ms"] < 3000:
                row.update(latency_ms=101)
            elif row["capture_ms"] >= 3000:
                row.update(latency_ms=100)
        check(490, 990)
        rows[65].update(fresh=False, height=360, latency_ms=900)
        check(1290, 990)
        check(None, 990, end=4299)
        for row in rows[70::10]:
            row.update(width=640, latency_ms=101)
        check(None, None)

    def test_minimum_fresh_and_missing_baseline(self):
        rows = [dict(capture_ms=2100 + i * 60, width=1280, height=720, latency_ms=30, fresh=True) for i in range(15)]
        self.assertEqual(video.recovery(rows, 1000, 2000, 3100), dict(time_to_720p_ms=100, time_to_latency_ms=None))
        rows[-1]["fresh"] = False
        self.assertIsNone(video.recovery(rows, 1000, 2000, 3100)["time_to_720p_ms"])


class Perceptual(unittest.TestCase):
    def test_click_and_quantum_buzz(self):
        t = np.arange(audio.RATE)
        sine = np.rint(5000 * np.sin(2 * np.pi * 375 * t / audio.RATE)).astype(np.int16)
        self.assertEqual(perceptual.artifacts(sine), (0, 0))
        step = np.where(t < audio.RATE // 2, -3000, 3000)
        self.assertEqual(perceptual.artifacts(step), (1, 0))
        noise = np.random.default_rng(8).normal(0, 5000, 128 * 64)
        buzz = noise * np.tile(np.hanning(128), 64)
        self.assertEqual(perceptual.artifacts(noise), (0, 0))
        self.assertEqual(perceptual.artifacts(buzz), (0, len(noise) / 48))
        self.assertEqual(perceptual.artifacts(buzz[:-1])[1], 0)

    def test_peak_loudness_and_rails(self):
        # At 12 kHz and pi/4 phase every sample reads 3 dB below the crest.
        wave = np.tile([25000, 25000, -25000, -25000], 12000).astype(np.int16)
        self.assertGreater(perceptual.true_peak(wave), 0)
        # EBU Tech 3341 mono 1 kHz reference at -23 LUFS (peak -20 dBFS).
        tone = np.rint(3276.8 * np.sin(np.arange(audio.RATE) * np.pi / 24)).astype(np.int16)
        self.assertAlmostEqual(perceptual.loudness(tone), -23, delta=0.1)
        self.assertIsNone(perceptual.loudness(tone[:19199]))
        self.assertIsNone(perceptual.loudness(np.ones_like(tone)))
        # A quiet segment below the relative gate must not dilute the tone.
        self.assertAlmostEqual(perceptual.loudness(np.r_[np.tile(tone, 10), np.tile(tone // 100, 10)]), -23, delta=0.2)
        rails = np.array([-32768, -32767, -32766, 32766, 32767], dtype=np.int16)
        self.assertEqual(perceptual.score(rails, np.zeros_like(rails))["clipped_samples"], 3)
        for silence in (tone[:0], np.zeros_like(tone)):
            self.assertIsNone(perceptual.true_peak(silence))
            self.assertIsNone(perceptual.loudness(silence))
            self.assertEqual(perceptual.artifacts(silence), (0, 0))

    def test_dnsmos_activity_windows_and_calibration(self):
        size = 144160
        with patch.object(perceptual, "_session") as session:
            run = session.return_value.run
            short = np.r_[np.ones(49 * audio.STEP) * 1000, np.zeros(48000)]
            self.assertEqual(perceptual.score_dnsmos(short), dict.fromkeys(perceptual.DNSMOS))
            session.assert_not_called()
            for length, calls in ((8000, 1), (size, 1), (size + 15999, 1), (2 * size, 2), (2 * size + 16000, 3)):
                run.reset_mock()
                run.side_effect = [[np.full((1, 3), i + 1)] for i in range(calls)]
                samples = np.random.default_rng(1).integers(-8192, 8192, 3 * length, dtype=np.int16)
                result = perceptual.score_dnsmos(samples)
                self.assertEqual(run.call_count, calls)
                window = run.call_args.args[1]["input_1"]
                self.assertEqual((window.shape, window.dtype), ((1, size), np.float32))
                if length < size:
                    self.assertTrue(np.array_equal(window[0, :length], window[0, length:2 * length]))
                if length == 2 * size + 16000:
                    np.testing.assert_array_equal(window[0], perceptual.resample_16k(samples)[-size:])
                    expected = np.mean([-0.06766283 * x**2 + 1.11546468 * x + 0.04602535 for x in (1, 2, 3)])
                    self.assertAlmostEqual(result["dnsmos_ovr"], expected)

    def test_pilot_and_warmup_boundaries(self):
        size = 2 * audio.RATE
        tone = np.rint(8000 * np.sin(2 * np.pi * 440 * np.arange(size) / audio.RATE)).astype(np.int16)
        stamped = (tone + audio.pilot(size, audio.AV_PILOT)).astype(np.int16)
        raw = stamped.copy()
        raw[:audio.RATE] = -32768
        matches = {i: i for i in range(0, size, audio.STEP)}
        clock = np.arange(size) / 48
        with patch.object(audio, "visqol", return_value=None), patch.object(perceptual, "score_dnsmos", return_value={}) as dns:
            result = audio.score(stamped, raw, clock, matches, [0] * len(matches), None, warmup_s=1)
        np.testing.assert_array_equal(dns.call_args.args[0], tone[audio.RATE:])
        self.assertEqual((result["clipped_samples"], result["clicks"]), (0, 0))
        self.assertEqual(result["true_peak_dbtp"], perceptual.true_peak(raw[audio.RATE:]))
        clock[38400:] += 1000
        latency = [0] * 80 + [1000] * 120
        with patch.object(audio, "visqol", return_value=None), patch.object(perceptual, "score_dnsmos", return_value={}) as dns:
            result = audio.score(stamped, raw, clock, matches, latency, None, warmup_s=1)
        np.testing.assert_array_equal(dns.call_args.args[0], tone[audio.RATE:])
        self.assertEqual(result["clipped_samples"], 0)


class Golden(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.enterClassContext(patch.object(perceptual, "score_dnsmos", return_value=dict.fromkeys(perceptual.DNSMOS)))
        directory = tempfile.TemporaryDirectory()
        cls.addClassCleanup(directory.cleanup)
        cls.root = Path(directory.name)
        raw = cls.root / "source.y4m"
        ffmpeg("-f", "lavfi", "-i", "testsrc2=s=1280x720:r=30:d=3", raw)
        # Repeat a phrase so a dropout could falsely match a later occurrence.
        wave = np.random.default_rng(42).normal(0, 2000, 48_000)
        cls.ref = cls.root / "reference"
        stamp(Video(raw), wave, cls.ref)
        cls.speech = audio.read_wav(cls.ref / "audio.wav")
        cls.frames = Video(cls.ref / "video.y4m")

    def setUp(self):
        directory = tempfile.TemporaryDirectory(dir=self.root)
        self.addCleanup(directory.cleanup)
        self.temp = Path(directory.name)

    def capture(self, ids, temp=None):
        path = (temp or self.temp) / "video.y4m"
        with path.open("wb") as file:
            file.write(b"YUV4MPEG2 W1280 H720 F30:1 Ip C420jpeg\n")
            for frame in ids:
                file.write(b"FRAME\n")
                file.write(self.frames[frame])
        return Video(path)

    def picture(self, ids, times, latency, warmup_s=0, temp=None):
        cap = self.capture(ids, temp)
        rows = video.timeline(self.frames, cap, shown(times), latency, warmup_s)
        return *video.measure(self.frames, cap, rows, temp or self.temp, warmup_s), rows

    def pictures(self, cases, warmup_s=0):
        """Measure each (ids, times, latency) in its own folder. VMAF runs outside the GIL, so threads suffice."""
        def measure(case):
            with tempfile.TemporaryDirectory(dir=self.temp) as temp:
                return self.picture(*case, warmup_s, Path(temp))

        with ThreadPoolExecutor(min(4, os.cpu_count() or 1)) as pool:
            return list(pool.map(measure, cases))

    def sound(self, pcm, warmup_s=0):
        return sound(self.speech, pcm, warmup_s)

    def layers(self, sizes):
        """Grade a lossless capture whose frame i was decoded at sizes[i], with 1 s of warmup."""
        with (self.temp / "video.y4m").open("wb") as file:
            file.write(b"YUV4MPEG2 W1280 H720 F30:1 Ip C420jpeg\n")
            for index, size in enumerate(sizes):
                frame = self.frames[index]
                file.write(b"FRAME\n" + (frame.tobytes() if size == (1280, 720) else upscaled(frame, *size)))
        audio.write_wav(self.temp / "audio.wav", self.speech)
        entries = [
            {"capture_ms": 70 + i * FRAME_MS, "width": w, "height": h} for i, (w, h) in enumerate(sizes)
        ]
        log = {"origin_ms": 0, "video": entries, "audio": [{"sample": 0, "capture_ms": 70}]}
        (self.temp / "timestamps.json").write_text(json.dumps(log))
        output = self.temp / "result"
        grade(self.ref, self.temp, output, warmup_s=1)
        rows = [json.loads(line) for line in (output / "timeline.jsonl").read_text().splitlines()]
        return json.loads((output / "report.json").read_text()), rows

    def clean(self, report):
        with patch.dict(POLICY, warmup_s=1):
            bundle.clean(report, bundle.metrics(report))

    def test_stamped_prefixes(self):
        raw = Video(self.root / "source.y4m")
        stamp(raw, self.speech[:48000], self.temp, (3, 1))
        single = self.temp / "single"
        stamp(raw, self.speech[:48000], single)
        for name in ("audio.wav", "video.y4m"):
            self.assertTrue(filecmp.cmp(single / name, self.temp / "3" / name, shallow=False))
        short = self.temp / "1"
        np.testing.assert_array_equal(audio.read_wav(short / "audio.wav"), audio.read_wav(single / "audio.wav")[:48000])
        frames = Video(short / "video.y4m")
        self.assertEqual(len(frames), 30)
        np.testing.assert_array_equal(frames.data, self.frames.data[:len(frames.data)])

    def test_interrupted_stamp_never_publishes_partial_output(self):
        output = self.temp / "fixture"
        data = b"YUV4MPEG2 W1280 H720 F30:1 Ip C420jpeg\nFRAME\n" + self.frames[0].tobytes()
        for durations in ((), (1, 2)):
            with self.subTest(durations=durations), self.assertRaisesRegex(ValueError, "truncated"):
                stamp(Stream(io.BytesIO(data + b"FRAME\n")), self.speech, output, durations)
            self.assertEqual(list(self.temp.iterdir()), [])
        with self.assertRaisesRegex(ValueError, "incomplete"):
            stamp(Stream(io.BytesIO(data)), self.speech, output, duration=1)
        with patch("grader.stamp.write_wav", side_effect=OSError("disk full")), self.assertRaisesRegex(OSError, "disk full"):
            stamp(Stream(io.BytesIO(data)), self.speech, output)
        self.assertEqual(list(self.temp.iterdir()), [])
        output.mkdir()
        (output / "audio.wav").write_bytes(b"keep")
        with self.assertRaises(FileExistsError):
            stamp(Stream(io.BytesIO(data)), self.speech, output)
        self.assertEqual((output / "audio.wav").read_bytes(), b"keep")

    def test_decoder_failure_after_last_frame(self):
        output = self.temp / "fixture"
        with (patch("sys.argv", ["stamp", str(output)]),
              patch("grader.stamp.fetch", return_value=self.ref / "audio.wav"),
              patch("grader.stamp.subprocess.Popen") as popen):
            decoder = popen.return_value.__enter__.return_value
            decoder.stdout = io.BytesIO(b"YUV4MPEG2 W1280 H720 F30:1 Ip C420jpeg\nFRAME\n" + self.frames[0].tobytes())
            decoder.wait.return_value = decoder.returncode = 1
            with self.assertRaises(subprocess.CalledProcessError):
                stamp_main()
        self.assertEqual(list(self.temp.iterdir()), [])

    def test_warmup_ramp_passes_clean(self):
        sizes = [(320, 180)] * 10 + [(640, 360)] * 10 + [(1280, 720)] * 70
        report, rows = self.layers(sizes)
        start = report["startup"]
        self.assertEqual(start["warmup_s"], 1)
        self.assertAlmostEqual(start["time_to_first_frame_ms"], 70)
        self.assertAlmostEqual(start["time_to_720p_ms"], 70 + 20 * FRAME_MS)
        self.assertAlmostEqual(start["time_to_first_audio_ms"], 70)
        self.assertNotIn("ttff_ms", report["video"])
        self.assertEqual(report["video"]["resolution_histogram"], {"1280x720": 60})
        self.assertAlmostEqual(report["video"]["effective_fps"], 30)
        self.assertGreater(report["video"]["vmaf"]["p05"], 95)
        self.assertEqual([row["phase"] for row in rows], ["warmup"] * 30 + ["steady"] * 60)
        self.assertEqual([(row["width"], row["height"]) for row in rows], sizes)
        self.clean(report)

    def test_upscaled_layer_fails_clean(self):
        report, _ = self.layers([(1280, 720)] * 40 + [(640, 360)] + [(1280, 720)] * 49)
        self.assertEqual(report["video"]["resolution_histogram"], {"1280x720": 59, "640x360": 1})
        with self.assertRaisesRegex(ValueError, "native 720p"):
            self.clean(report)

    def test_late_720p_fails_clean(self):
        # Every scored frame is 720p, but the first was shown after the deadline.
        report, _ = self.layers([(640, 360)] * 30 + [(1280, 720)] * 60)
        self.assertEqual(report["video"]["resolution_histogram"], {"1280x720": 60})
        with self.assertRaisesRegex(ValueError, "within the warmup"):
            self.clean(report)

    def test_stall_across_warmup(self):
        cases = []
        for burst in (False, True):
            # Stop after frame 19 and resume at frame 50, with or without the backlog.
            resume = 50 + 50 * FRAME_MS
            backlog = list(range(20, 50)) if burst else []
            ids = [*range(20), *backlog, *range(50, 90)]
            times = [50 + i * FRAME_MS for i in range(20)]
            times += [resume - 1 + i / 100 for i in range(len(backlog))]
            times += [50 + i * FRAME_MS for i in range(50, 90)]
            cases.append((ids, times, [50] * 300))
        for burst, (v, _, _) in zip((False, True), self.pictures(cases, warmup_s=1), strict=True):
            with self.subTest(burst=burst):
                # Only the part after the boundary counts.
                self.assertAlmostEqual(v["max_freeze_ms"], 20 * FRAME_MS, delta=1.1)
                self.assertAlmostEqual(v["freeze_pct"], 100 / 3, delta=0.1)
                self.assertAlmostEqual(v["effective_fps"], 30 if burst else 20)
                self.assertAlmostEqual(v["frames_received_pct"], 100 if burst else 200 / 3)

    def test_warmup_stall_and_outages(self):
        def case(ids, delay=50):
            return ids, [delay + i * FRAME_MS for i in ids], [50] * 300

        (v, *_), (late, *_), *lost = self.pictures([
            case([*range(5), *range(25, 90)]), case(range(60, 90), 0), case(range(20)), case(())], warmup_s=1)
        self.assertEqual((v["max_freeze_ms"], v["freeze_pct"], v["frames_received_pct"]), (0, 0, 100))
        # Nothing before the window: the missing prefix is a freeze from its start.
        self.assertAlmostEqual(late["max_freeze_ms"], 1000)
        self.assertAlmostEqual(late["freeze_pct"], 50)
        # Nothing after it, or nothing at all.
        for v, _, _ in lost:
            self.assertAlmostEqual(v["max_freeze_ms"], 2000)
            self.assertAlmostEqual(v["freeze_pct"], 100)
            self.assertEqual((v["effective_fps"], v["resolution_histogram"], v["vmaf"]), (0, {}, None))

    def test_audio_after_warmup(self):
        pcm = self.speech.copy()
        pcm[:36000] = 0
        # Silence across the boundary counts only from the boundary.
        gaps = pcm.copy()
        gaps[36000:57600] = 0
        gaps[96000:105600] = 0
        # Losing the whole window leaves only warmup matches to place it.
        gone = np.r_[self.speech[:48000], np.zeros(96000, "<i2")]
        (a, latency), (gapped, _), (lost, _) = POOL.map(sound, repeat(self.speech), (pcm, gaps, gone), repeat(1))
        self.assertEqual((a["silence_pct"], a["underruns"], a["audio_coverage_pct"]), (0, 0, 100))
        self.assertEqual(latency[:75], [None] * 75)
        self.assertAlmostEqual(latency[75], 70)
        self.assertAlmostEqual(gapped["silence_pct"], 20)
        self.assertAlmostEqual(gapped["audio_coverage_pct"], 80)
        self.assertEqual(gapped["underruns"], 2)
        # A stall from 0.8 s whose backlog plays a second late counts from the boundary.
        clock = 70 + np.arange(len(self.speech)) / 48
        clock[38400:] += 1000
        a, _ = audio.measure(self.speech, self.speech, clock, self.temp, 1)
        self.assertAlmostEqual(a["silence_pct"], 80 / 3)
        self.assertEqual((a["underruns"], a["audio_coverage_pct"]), (1, 100))
        self.assertEqual((lost["silence_pct"], lost["audio_coverage_pct"], lost["visqol_mos"]), (100, 0, None))

    def test_bad_warmup_and_native_size(self):
        self.capture([0])
        audio.write_wav(self.temp / "audio.wav", self.speech[:0])
        path = self.temp / "timestamps.json"
        path.write_text(json.dumps({"origin_ms": 0, "video": log_video([5]), "audio": []}))
        for warmup in (-1, 3, 1.5):
            with self.subTest(warmup=warmup), self.assertRaisesRegex(ValueError, "warmup"):
                grade(self.ref, self.temp, self.temp / "result", warmup)
        for size, error in (((1920, 1080), "canvas"), ((0, 720), "native"), ((1280.0, 720), "native")):
            path.write_text(json.dumps({"origin_ms": 0, "video": log_video([5], size), "audio": []}))
            with self.subTest(size=size), self.assertRaisesRegex(ValueError, error):
                grade(self.ref, self.temp, self.temp / "result")

    def test_small_canvas(self):
        # The grader once enlarged these itself, about 10 VMAF points kinder than the capture does.
        ffmpeg("-i", self.ref / "video.y4m", "-vf", "scale=320:180", self.temp / "video.y4m")
        with self.assertRaisesRegex(ValueError, "1280x720 capture, got 320x180"):
            grade(self.ref, self.temp, self.temp / "result")

    def test_lag_and_scaled_h264(self):
        compressed = self.temp / "low.mp4"
        ffmpeg(
            "-i",
            self.ref / "video.y4m",
            "-vf",
            "scale=426:240",
            "-c:v",
            "libx264",
            "-b:v",
            "200k",
            "-maxrate",
            "200k",
            "-bufsize",
            "200k",
            compressed,
        )
        ffmpeg("-i", compressed, "-vf", "scale=1280:720:flags=bilinear", self.temp / "video.y4m")
        audio.write_wav(self.temp / "audio.wav", np.pad(self.speech, (24_000, 0)))
        log = {
            "origin_ms": 5000,
            "video": log_video([5070 + i * 1000 / 30 for i in range(90)], (426, 240)),
            "audio": [{"sample": 0, "capture_ms": 5070}],
        }
        (self.temp / "timestamps.json").write_text(json.dumps(log))
        output = self.temp / "result"
        grade(self.ref, self.temp, output)
        report = json.loads((output / "report.json").read_text())
        self.assertEqual(report["schema_version"], 14)
        self.assertEqual(report["dnsmos_model_sha256"], perceptual.DNSMOS_MODEL[1])
        v, a, sync = report["video"], report["audio"], report["av_sync"]
        self.assertEqual(v["resolution_histogram"], {"426x240": 90})
        self.assertEqual(v["frames_received_pct"], 100)
        self.assertAlmostEqual(v["freeze_pct"], 0)
        self.assertAlmostEqual(v["effective_fps"], 30)
        self.assertEqual(report["startup"]["warmup_s"], 0)
        self.assertEqual(report["startup"]["time_to_first_frame_ms"], 70)
        self.assertIsNone(report["startup"]["time_to_720p_ms"])
        self.assertAlmostEqual(report["startup"]["time_to_first_audio_ms"], 570)
        self.assertLess(v["vmaf"]["mean"], 80)
        self.assertLess(v["vmaf"]["p05"], v["vmaf"]["mean"])
        self.assertEqual(a["audio_coverage_pct"], 100)
        self.assertEqual(a["silence_pct"], 0)
        self.assertEqual(a["underruns"], 0)
        self.assertAlmostEqual(a["visqol_mos"], 4.7321, places=4)
        for p in ("p50", "p95", "p99"):
            self.assertAlmostEqual(v["latency_ms"][p], 70)
            self.assertAlmostEqual(a["latency_ms"][p], 570)
            self.assertAlmostEqual(sync["lip_sync_ms"][p], 500)
        self.assertEqual(sync["within_10ms_pct"], 0)
        self.assertEqual(sync["within_45ms_pct"], 0)
        rows = [json.loads(line) for line in (output / "timeline.jsonl").read_text().splitlines()]
        self.assertEqual([row["frame_id"] for row in rows], list(range(90)))
        self.assertAlmostEqual(rows[-1]["lip_sync_ms"], 500)
        ffmpeg(
            "-xerror", "-i", output / "comparison.mp4", "-map", "0:v", "-map", "0:a", "-f", "null", "-"
        )

    def test_opus_concealment(self):
        # libopus synthesizes the missing speech, with the decoder delay accounted
        # for in the mask. The old full-band matcher is Voice's calibration baseline.
        from .test_voice import spoken
        from .voice import calibrate, full_band

        _, reference = spoken()
        pcm, concealed = calibrate.damaged(reference, 40)["opus PLC"]
        clock = np.arange(len(pcm)) / 48
        matches, latency = audio.align(reference, pcm, clock)
        baseline = full_band.locate(reference, pcm, clock)
        fake = {i * audio.STEP for i in np.flatnonzero(concealed)}
        self.assertLess(len(fake.intersection(matches)), len(fake.intersection(baseline)))
        self.assertTrue(any(value is not None for value in latency[:14]))
        self.assertTrue(any(value is not None for value in latency[-14:]))

    def test_alignment_reacquires_after_voice_blackout_and_latency_jump(self):
        from .test_voice import spoken

        _, stamped = spoken(4)
        start = 48_000 + 240
        jump = 2 * 48_000
        capture = np.concatenate((stamped[:start], np.zeros(jump, dtype=stamped.dtype), stamped[start:]))
        clock = np.arange(len(capture)) / 48
        matches = audio.locate(stamped, capture, clock, full_scan_blocks=0)
        before = [position for sample, position in matches.items() if sample < start]
        after = [position for sample, position in matches.items() if sample >= start]
        self.assertGreater(len(before), 100)
        self.assertGreater(len(after), 100)
        self.assertGreater(np.median(after) - np.median(before), jump / 2)

        blackout_start = 2 * 48_000 + 120
        blackout = 48_000
        capture = stamped.copy()
        capture[blackout_start : blackout_start + blackout] = 0
        matches = audio.locate(stamped, capture, np.arange(len(capture)) / 48, full_scan_blocks=0)
        self.assertTrue(any(sample < blackout_start for sample in matches))
        self.assertTrue(any(sample >= blackout_start + blackout for sample in matches))

    def test_missing_packet_and_concealment(self):
        pcm = self.speech.copy()
        # Conceal two 20 ms packets by repeating the preceding samples.
        pcm[72000:73920] = pcm[70080:72000]
        # Omit an earlier 20 ms packet in the middle of a correlation anchor.
        keep = np.r_[0:49920, 50880 : len(pcm)]
        a, latency = audio.measure(self.speech, pcm[keep], 80 + keep / 48, self.temp)
        self.assertEqual(a["audio_coverage_pct"], 98)
        self.assertEqual([i for i, t in enumerate(latency) if t is None], [104, 105, 150, 151, 152, 153])
        self.assertEqual(a["underruns"], 1)
        self.assertAlmostEqual(a["silence_pct"], 100 / 150)
        self.assertAlmostEqual(a["latency_ms"]["p95"], 80)

    def waits(self, pcm, waits):
        """Run waiting() once per case, several at a time."""
        return POOL.map(waiting, repeat(self.speech), pcm, waits)

    def test_late_packet_loses_nothing_it_carried(self):
        steps = range(20, 280, 20)
        delays = (0.03, 0.5, 1.9)
        # Inside a step, as Opus lookahead puts every packet boundary.
        results = self.waits(repeat(self.speech), [{step * 480 + 200: ms for step in steps} for ms in delays])
        for ms, (lost, latency) in zip(delays, results, strict=True):
            with self.subTest(ms=ms):
                self.assertEqual(lost, set())
                # Each wait delays all later sound for good.
                for count, step in enumerate(steps, 1):
                    self.assertAlmostEqual(latency[step + 1], 70 + count * ms, delta=0.2)

    def test_epoch_one_keeps_raw_wait_comparison(self):
        # At a 21 ms start, the exact 2 ms wait rounds down in the raw subtraction.
        pcm = self.speech[:audio.BLOCK]
        clock = 21 + np.arange(len(pcm)) / 48
        clock[240:] = 28 + np.arange(len(pcm) - 240) / 48
        _, legacy = audio.align(pcm, pcm, clock)
        _, rounded = audio.align(pcm, pcm, clock, round_wait=True)
        self.assertEqual(legacy, [21] + [23] * 9)
        self.assertEqual(rounded, [None] + [23] * 9)

    def test_stall_loses_the_step_it_interrupts(self):
        # Waits add up within a step.
        cases = [*({60 * 480 + 200: ms} for ms in (2.1, 10, 500)), {60 * 480 + 100: 1.2, 60 * 480 + 300: 1.2}]
        for waits, (lost, _) in zip(cases, self.waits(repeat(self.speech), cases), strict=True):
            with self.subTest(waits=waits):
                self.assertEqual(lost, {60})

    def test_short_wait_hides_no_lost_packet(self):
        start = 60 * 480 + 200
        losses = (2.5, 10, 20)
        captures = [np.delete(self.speech, slice(start, start + round(ms * 48))) for ms in losses]
        # What follows a lost packet may play at once, a little late, or after the whole gap.
        results = zip(losses, *(self.waits(captures, waits) for waits in (
            repeat({}), repeat({start: 1.9}), [{start: ms} for ms in losses])), strict=True)
        for ms, (gapless, _), (late, _), (whole, _) in results:
            with self.subTest(ms=ms):
                self.assertTrue(gapless)
                self.assertLessEqual(gapless, late)
                self.assertLessEqual(gapless | {60}, whole)

    def test_catch_up_and_postroll(self):
        ids = [0, *range(16, 90), *([89] * 30)]
        times = [600 + i * 1000 / 30 for i in range(len(ids))]
        heard = POOL.submit(sound, self.speech, np.pad(self.speech, (0, 48000)))
        v, _, _ = self.picture(ids, times, [100] * 300)
        self.assertAlmostEqual(v["frames_received_pct"], 100 * 75 / 90)
        self.assertEqual(v["max_freeze_ms"], 0)
        self.assertEqual(v["freeze_pct"], 0)
        self.assertAlmostEqual(v["effective_fps"], 25)
        a, _ = heard.result()
        self.assertEqual(a["audio_coverage_pct"], 100)
        self.assertEqual(a["silence_pct"], 0)
        self.assertEqual(a["underruns"], 0)

    def test_repeated_opus(self):
        # Band-limit a repeating phrase to leave Opus a speech-like bandwidth.
        bins = np.fft.rfft(self.speech[:48000])
        bins[4000:] = 0
        phrase = np.fft.irfft(bins) * 3
        pilot = np.random.default_rng(1).choice([-400, 400], 18000).repeat(8)
        ref = (np.tile(phrase, 3) + pilot).astype("<i2")
        audio.write_wav(self.temp / "in.wav", ref)
        ffmpeg("-i", self.temp / "in.wav", "-c:a", "libopus", "-b:a", "32k", self.temp / "opus.ogg")
        ffmpeg("-i", self.temp / "opus.ogg", self.temp / "out.wav")
        pcm = audio.read_wav(self.temp / "out.wav")
        a, latency = audio.measure(ref, pcm, 70 + np.arange(len(pcm)) / 48, self.temp)
        self.assertEqual(a["audio_coverage_pct"], 100)
        np.testing.assert_allclose(latency, 70, atol=1)

    def test_loop_after_missing_tail(self):
        ids = [*range(1, 89), 0]
        times = [100 + i * 1000 / 30 for i in [*range(1, 89), 90]]
        v, _, rows = self.picture(ids, times, [100] * 300)
        self.assertEqual(rows[-1]["frame_id"], 0)
        self.assertFalse(rows[-1]["fresh"])
        self.assertAlmostEqual(v["frames_received_pct"], 100 * 88 / 90)
        self.assertAlmostEqual(v["effective_fps"], 88 / 3)
        self.assertEqual(v["max_freeze_ms"], 0)

    def test_cadence_and_stall_boundary(self):
        # Two of every three source frames, as on a 20 fps rung.
        ids = [i for i in range(90) if i % 3 != 2]
        stalls = (149.99, 0), (150, 150)
        (v, *_), *stalled = self.pictures([
            (ids, [70 + i * FRAME_MS for i in ids], [70] * 300),
            *((range(90), [70 + i * FRAME_MS + (extra if i >= 45 else 0) for i in range(90)], [70] * 300) for extra, _ in stalls)])
        self.assertEqual((v["freeze_pct"], v["max_freeze_ms"]), (0, 0))
        self.assertAlmostEqual(v["cadence_jitter_ms"], FRAME_MS)
        self.assertAlmostEqual(v["effective_fps"], 20)
        for (extra, expected), (v, *_) in zip(stalls, stalled, strict=True):
            self.assertEqual(v["max_freeze_ms"], expected)
            self.assertAlmostEqual(v["freeze_pct"], 100 * expected / (3000 + extra))
            self.assertAlmostEqual(v["effective_fps"], 90000 / (3000 + extra))
            self.assertEqual(v["cadence_jitter_ms"], 0)

    def test_queue_drain(self):
        times = [600 + i * 30 for i in range(90)]
        v, _, _ = self.picture(range(90), times, [70] * 300)
        self.assertAlmostEqual(v["effective_fps"], 30)
        self.assertAlmostEqual(v["cadence_jitter_ms"], FRAME_MS - 30)

    def test_sync_interpolates_only_matched_neighbors(self):
        latency = [None] * 300
        latency[0] = 10
        latency[3:5] = [40, 70]
        latency[6:8] = [70, 100]
        latency[13] = latency[17] = 110  # within half a step
        latency[24] = latency[26] = 110  # too far
        _, sync, rows = self.picture(range(9), [100 + i * FRAME_MS for i in range(9)], latency)
        self.assertEqual([row["lip_sync_ms"] is None for row in rows], [False] * 3 + [True, False, False] + [True] * 3)
        np.testing.assert_allclose([row["lip_sync_ms"] for row in rows if row["lip_sync_ms"] is not None],
                                   [-90, -50, -10, 10, 10])
        self.assertAlmostEqual(sync["lip_sync_ms"]["p05"], -82)
        self.assertAlmostEqual(sync["lip_sync_ms"]["abs_p95"], 82)
        self.assertAlmostEqual(sync["lip_sync_ms"]["p95"], 10)

    def test_one_second_hold(self):
        ids = [*range(30), *([29] * 30), *range(60, 90)]
        v, _, rows = self.picture(ids, [50 + i * 1000 / 30 for i in range(90)], [50] * 300)
        self.assertAlmostEqual(v["max_freeze_ms"], 1000)
        self.assertAlmostEqual(v["freeze_pct"], 100 / 3)
        self.assertAlmostEqual(v["frames_received_pct"], 200 / 3)
        self.assertAlmostEqual(v["effective_fps"], 20)
        self.assertAlmostEqual(v["latency_ms"]["p95"], 50)
        self.assertFalse(rows[59]["fresh"])
        self.assertAlmostEqual(rows[59]["latency_ms"], 1050)

    def test_every_other_frame_and_variable_sync(self):
        ids = range(0, 90, 2)
        times = [100 + i * 1000 / 30 for i in ids]
        v, sync, _ = self.picture(ids, times, [50] * 100 + [80] * 100 + [105] * 100)
        self.assertAlmostEqual(v["effective_fps"], 15)
        self.assertEqual(v["frames_received_pct"], 50)
        self.assertEqual(v["max_freeze_ms"], 0)
        self.assertEqual(v["freeze_pct"], 0)
        self.assertGreater(v["vmaf"]["p05"], 95)
        self.assertGreater(v["vmaf"]["mean"], 95)
        self.assertAlmostEqual(sync["lip_sync_ms"]["p50"], -20)
        self.assertAlmostEqual(sync["lip_sync_ms"]["p95"], 5)
        self.assertAlmostEqual(sync["within_10ms_pct"], 100 / 3)
        self.assertAlmostEqual(sync["within_45ms_pct"], 200 / 3)

    def test_lost_start_and_tail(self):
        heard = POOL.submit(sound, self.speech, self.speech[:-24000])
        v, _, _ = self.picture(range(3, 75), [40 + i * 1000 / 30 for i in range(3, 75)], [40] * 300)
        self.assertAlmostEqual(v["latency_ms"]["p50"], 40)
        self.assertAlmostEqual(v["max_freeze_ms"], 500)
        self.assertAlmostEqual(v["freeze_pct"], 100 / 6)
        self.assertEqual(v["frames_received_pct"], 80)
        a, latency = heard.result()
        self.assertAlmostEqual(a["audio_coverage_pct"], 500 / 6)
        self.assertEqual(a["underruns"], 1)
        self.assertEqual(latency[-50:], [None] * 50)

    def test_missing_tail_replay(self):
        self.capture(range(75))
        audio.write_wav(self.temp / "audio.wav", self.speech[:-24000])
        log = {
            "origin_ms": 0,
            "video": log_video([500 + i * 1000 / 30 for i in range(75)]),
            "audio": [{"sample": 0, "capture_ms": 500}],
        }
        (self.temp / "timestamps.json").write_text(json.dumps(log))
        result, serial = self.temp / "result", self.temp / "serial"
        with ThreadPoolExecutor(2) as pool:
            list(pool.map(grade, repeat(self.ref), repeat(self.temp), (result, serial), repeat(0), (None, 1)))
        for name in ("report.json", "timeline.jsonl"):
            self.assertEqual((serial / name).read_bytes(), (result / name).read_bytes())
        for folder in (serial, result):
            frames = subprocess.check_output([
                "ffprobe", "-v", "error", "-select_streams", "v", "-count_frames",
                "-show_entries", "stream=nb_read_frames", "-of", "csv=p=0", folder / "comparison.mp4",
            ])
            self.assertEqual(int(frames), 105)
        durations = subprocess.check_output(
            [
                "ffprobe",
                "-v",
                "error",
                "-show_entries",
                "stream=duration",
                "-of",
                "csv=p=0",
                result / "comparison.mp4",
            ],
            text=True,
        )
        video_seconds, audio_seconds = map(float, durations.splitlines())
        self.assertAlmostEqual(video_seconds, 3.5, places=3)
        self.assertAlmostEqual(audio_seconds, 3.5, delta=0.022)

    def test_silent_gap(self):
        gap = self.speech.copy()
        gap[48000:72000] = 0
        a, latency = self.sound(gap)
        self.assertAlmostEqual(a["silence_pct"], 100 / 6)
        self.assertAlmostEqual(a["audio_coverage_pct"], 500 / 6)
        self.assertEqual(a["underruns"], 1)
        self.assertEqual(latency[100:150], [None] * 50)
        self.assertAlmostEqual(a["latency_ms"]["p95"], 70)
        self.assertAlmostEqual(a["visqol_mos"], 4.7321, places=4)

    def test_full_band_distortion_and_clock_step(self):
        # Remove high frequencies without removing the timing pilot.
        bins = np.fft.rfft(self.speech)
        bins[9000 * 3 :] = 0
        degraded = np.fft.irfft(bins).astype("<i2")
        path = self.temp / "timestamps.json"
        path.write_text(
            json.dumps(
                {
                    "origin_ms": 3000,
                    "video": [],
                    "audio": [{"sample": 0, "capture_ms": 3050}, {"sample": 96000, "capture_ms": 5150}],
                }
            )
        )
        _, clock = clocks(path, 0, len(degraded))
        a, _ = audio.measure(self.speech, degraded, clock, self.temp)
        self.assertLess(a["visqol_mos"], 4)
        self.assertAlmostEqual(a["latency_ms"]["p50"], 50, delta=1)
        self.assertAlmostEqual(a["latency_ms"]["p95"], 150, delta=1)
        self.assertEqual(a["audio_coverage_pct"], 100)

        self.assertAlmostEqual(a["silence_pct"], 100 / 31)
        self.assertEqual(a["underruns"], 1)

    def test_unrelated_audio_is_not_silence(self):
        noise = np.random.default_rng(5).normal(0, 2000, len(self.speech)).astype("<i2")
        a, _ = self.sound(noise)
        self.assertEqual(a["audio_coverage_pct"], 0)
        self.assertEqual(a["silence_pct"], 0)
        self.assertIsNone(a["visqol_mos"])
        self.assertIsNone(a["latency_ms"])

    def test_video_latency_step_and_barcode_mask(self):
        ids = list(range(30))
        times = [80 + i * 1000 / 30 + (60 if i >= 20 else 0) for i in ids]
        clean, _, _ = self.picture(ids, times, [80] * 300)
        self.assertAlmostEqual(clean["latency_ms"]["p50"], 80)
        self.assertAlmostEqual(clean["latency_ms"]["p95"], 140)
        # Damage a whole copy on every frame, preserving the underlying picture.
        path = self.temp / "video.y4m"
        cap = Video(path)
        with path.open("r+b") as f:
            for start in cap.offsets:
                for row in range(36):
                    f.seek(start + row * 1280)
                    f.write(bytes(425))
        other = self.temp / "masked"
        other.mkdir()
        rows = video.timeline(self.frames, cap, shown(times), [80] * 300, 0)
        damaged, _ = video.measure(self.frames, cap, rows, other, 0)
        self.assertEqual(damaged, clean)

    def test_high_qp_180p(self):
        compressed = self.temp / "low.mp4"
        ffmpeg("-i", self.ref / "video.y4m", "-vf", "scale=320:180:flags=bilinear",
               "-c:v", "libx264", "-qp", "51", compressed)
        ffmpeg("-i", compressed, "-vf", "scale=1280:720:flags=bilinear", self.temp / "video.y4m")
        cap = Video(self.temp / "video.y4m")
        self.assertEqual([decode(cap, i) for i in range(len(cap))], list(range(90)))

    def test_scored_unreadable_frames(self):
        cap = self.capture([0, 30, 31, 32])
        with (self.temp / "video.y4m").open("r+b") as f:
            for i in (0, 2, 3):
                f.seek(cap.offsets[i])
                f.write(bytes(1280 * 36))
        rows = video.timeline(self.frames, cap, shown([50, 1050, 1080, 1110]), [None] * 300, 1)
        v, sync = video.measure(self.frames, cap, rows, self.temp, 1)
        self.assertEqual([row["frame_id"] for row in rows], [None, 30, None, None])
        self.assertEqual(v["unreadable_frames"], 2)
        self.assertIsNone(v["cadence_jitter_ms"])
        self.assertIsNone(sync["lip_sync_ms"])
        self.assertAlmostEqual(v["frames_received_pct"], 100 / 60)

    def test_strip_damage(self):
        cap = self.capture([57])
        path = self.temp / "video.y4m"
        with path.open("r+b") as f:
            for row in range(36):
                f.seek(cap.offsets[0] + row * 1280)
                f.write(bytes(425))
            f.flush()
            self.assertEqual(decode(cap, 0), 57)
            f.seek(cap.offsets[0])
            f.write(bytes(1280 * 36))
        self.assertIsNone(decode(cap, 0))

    def test_no_unpaired_scores(self):
        v = {
            "vmaf": {"mean": 90, "p05": 85},
            "frames_received_pct": 50,
            "freeze_pct": 50,
            "max_freeze_ms": 150,
            "unreadable_frames": 0,
            "cadence_jitter_ms": None,
        }
        a = {"visqol_mos": 4, "audio_coverage_pct": 80, "silence_pct": 20, "underruns": 1}
        start = dict(warmup_s=0, time_to_first_frame_ms=1, time_to_720p_ms=None, time_to_first_audio_ms=2.5)
        a.update(perceptual.score(self.speech, self.speech))
        sync = {"lip_sync_ms": None}
        provenance = dict(dnsmos_model_sha256=perceptual.DNSMOS_MODEL[1])
        serialize(start, v, a, sync, **provenance)
        with self.assertRaisesRegex(ValueError, "dnsmos_model_sha256"):
            serialize(start, v, a, sync, dnsmos_model_sha256="0" * 64)
        for key, value in (("clicks", -1), ("clipped_samples", True), ("buzz_ms", -0.1),
                           ("true_peak_dbtp", "0"), ("loudness_lufs", float("inf")), ("dnsmos_sig", 3)):
            with self.subTest(key=key), self.assertRaises(ValueError):
                serialize(start, v, {**a, key: value}, sync, **provenance)
        for bad in (
            None,
            {k: x for k, x in start.items() if k != "time_to_720p_ms"},
            {**start, "warmup_s": 1.5},
            {**start, "time_to_first_audio_ms": -1},
        ):
            with self.subTest(startup=bad), self.assertRaises(ValueError):
                serialize(bad, v, a, sync, **provenance)
        for section, key in (
            (v, "frames_received_pct"),
            (v, "freeze_pct"),
            (v, "unreadable_frames"),
            (v, "cadence_jitter_ms"),
            (a, "audio_coverage_pct"),
            (a, "silence_pct"),
            *((a, key) for key in perceptual.METRICS),
        ):
            value = section.pop(key)
            with self.assertRaisesRegex(ValueError, key):
                serialize(start, v, a, sync, **provenance)
            section[key] = value

    def test_bad_cache_and_logs(self):
        source = self.temp / "source"
        source.write_bytes(b"fixture")
        asset = (source.as_uri(), hashlib.sha256(b"fixture").hexdigest())
        cache = self.temp / "cache"
        cached = fetch(cache, asset)
        source.unlink()
        self.assertEqual(fetch(cache, asset).read_bytes(), b"fixture")
        cached.write_bytes(b"broken")
        with self.assertRaisesRegex(ValueError, "SHA-256"):
            fetch(cache, asset)
        source.write_text(json.dumps({"origin_ms": 10, "video": log_video([15, 15]), "audio": []}))
        with self.assertRaisesRegex(ValueError, "video"):
            clocks(source, 2, 100)
        with self.assertRaisesRegex(ValueError, "video"):
            clocks(source, 3, 100)

    def test_fetch_sends_user_agent(self):
        payload = b"voice-corpus-asset"
        seen = []

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                seen.append(self.headers.get("User-Agent"))
                if self.headers.get("User-Agent") != USER_AGENT:
                    self.send_response(403)
                    self.end_headers()
                    return
                self.send_response(200)
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def log_message(self, format, *args):
                pass

        server = HTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            url = f"http://127.0.0.1:{server.server_port}/manifest.json"
            digest = hashlib.sha256(payload).hexdigest()
            cached = fetch(self.temp / "http-cache", (url, digest))
            self.assertEqual(cached.read_bytes(), payload)
            self.assertEqual(seen, [USER_AGENT])
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)


class LongAlignment(unittest.TestCase):
    def test_long_alignment_matches_full_scan_reference(self):
        cases = ((70, 64), (40, 64), (40, 10**9), (70, 10**9))
        local, short, full_short, full = POOL.map(alignment_case, cases)
        for seconds, found, expected in ((40, short, full_short), (70, local, full)):
            with self.subTest(seconds=seconds):
                self.assertEqual(found, expected)
