"""Deterministic media defects exercised through the production scorers."""

import hashlib
import json
import subprocess
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import numpy as np

from . import audio, video
from .grade import clocks
from .report import serialize
from .stamp import USER_AGENT, fetch, stamp
from .y4m import Video, decode


def ffmpeg(*args):
    subprocess.run(["ffmpeg", "-v", "error", *args], check=True)


class Golden(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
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

    def capture(self, ids):
        path = self.temp / "video.y4m"
        with path.open("wb") as file:
            file.write(b"YUV4MPEG2 W1280 H720 F30:1 Ip C420jpeg\n")
            for frame in ids:
                file.write(b"FRAME\n")
                file.write(self.frames[frame])
        return Video(path)

    def picture(self, ids, times, latency):
        return video.measure(self.frames, self.capture(ids), times, latency, self.temp)

    def sound(self, pcm):
        return audio.measure(self.speech, pcm, 70 + np.arange(len(pcm)) / 48, self.temp)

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
        ffmpeg("-i", compressed, self.temp / "video.y4m")
        audio.write_wav(self.temp / "audio.wav", np.pad(self.speech, (24_000, 0)))
        log = {
            "origin_ms": 5000,
            "video_ms": [5070 + i * 1000 / 30 for i in range(90)],
            "audio": [{"sample": 0, "capture_ms": 5070}],
        }
        (self.temp / "timestamps.json").write_text(json.dumps(log))
        output = self.temp / "result"
        subprocess.run(["grader/grade", self.ref, self.temp, output], check=True)
        report = json.loads((output / "report.json").read_text())
        self.assertEqual(report["schema_version"], 2)
        v, a, sync = report["video"], report["audio"], report["av_sync"]
        self.assertEqual(v["resolution_histogram"], {"426x240": 90})
        self.assertEqual(v["frames_received_pct"], 100)
        self.assertAlmostEqual(v["freeze_pct"], 0)
        self.assertAlmostEqual(v["effective_fps"], 30)
        self.assertEqual(v["ttff_ms"], 70)
        self.assertLess(v["vmaf"]["mean"], 80)
        self.assertLess(v["vmaf"]["p05"], v["vmaf"]["mean"])
        self.assertEqual(a["audio_coverage_pct"], 100)
        self.assertEqual(a["silence_pct"], 0)
        self.assertEqual(a["underruns"], 0)
        self.assertAlmostEqual(a["visqol_mos"], 4.7321, places=4)
        for p in ("p50", "p95"):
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

    def test_catch_up_and_postroll(self):
        ids = [0, *range(16, 90), *([89] * 30)]
        times = [600 + i * 1000 / 30 for i in range(len(ids))]
        v, _, _ = self.picture(ids, times, [100] * 300)
        self.assertAlmostEqual(v["frames_received_pct"], 100 * 75 / 90)
        self.assertEqual(v["max_freeze_ms"], 0)
        self.assertEqual(v["freeze_pct"], 0)
        self.assertAlmostEqual(v["effective_fps"], 30)
        a, _ = self.sound(np.pad(self.speech, (0, 48000)))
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
        self.assertAlmostEqual(v["max_freeze_ms"], 1000 / 30)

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
        self.assertAlmostEqual(v["max_freeze_ms"], 1000 / 30)
        self.assertAlmostEqual(v["freeze_pct"], 50)
        self.assertGreater(v["vmaf"]["p05"], 95)
        self.assertGreater(v["vmaf"]["mean"], 95)
        self.assertAlmostEqual(sync["lip_sync_ms"]["p50"], -20)
        self.assertAlmostEqual(sync["lip_sync_ms"]["p95"], 5)
        self.assertAlmostEqual(sync["within_10ms_pct"], 100 / 3)
        self.assertAlmostEqual(sync["within_45ms_pct"], 200 / 3)

    def test_lost_start_and_tail(self):
        v, _, _ = self.picture(range(3, 75), [40 + i * 1000 / 30 for i in range(3, 75)], [40] * 300)
        self.assertAlmostEqual(v["ttff_ms"], 140)
        self.assertAlmostEqual(v["latency_ms"]["p50"], 40)
        self.assertAlmostEqual(v["max_freeze_ms"], 500)
        self.assertAlmostEqual(v["freeze_pct"], 100 / 6)
        self.assertEqual(v["frames_received_pct"], 80)
        a, latency = self.sound(self.speech[:-24000])
        self.assertAlmostEqual(a["audio_coverage_pct"], 500 / 6)
        self.assertEqual(a["underruns"], 1)
        self.assertEqual(latency[-50:], [None] * 50)

    def test_missing_tail_replay(self):
        self.capture(range(75))
        audio.write_wav(self.temp / "audio.wav", self.speech[:-24000])
        log = {
            "origin_ms": 0,
            "video_ms": [500 + i * 1000 / 30 for i in range(75)],
            "audio": [{"sample": 0, "capture_ms": 500}],
        }
        (self.temp / "timestamps.json").write_text(json.dumps(log))
        result = self.temp / "result"
        subprocess.run(["grader/grade", self.ref, self.temp, result], check=True)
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
                    "video_ms": [],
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
        self.assertAlmostEqual(clean["ttff_ms"], 80)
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
        damaged, _, _ = video.measure(self.frames, cap, times, [80] * 300, other)
        self.assertEqual(damaged, clean)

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
            "max_freeze_ms": 50,
        }
        a = {"visqol_mos": 4, "audio_coverage_pct": 80, "silence_pct": 20, "underruns": 1}
        for section, key in (
            (v, "frames_received_pct"),
            (v, "freeze_pct"),
            (a, "audio_coverage_pct"),
            (a, "silence_pct"),
        ):
            value = section.pop(key)
            with self.assertRaisesRegex(ValueError, key):
                serialize(v, a, {})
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
        source.write_text('{"origin_ms": 10, "video_ms": [15,15], "audio": []}')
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
