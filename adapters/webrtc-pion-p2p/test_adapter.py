"""Exercise the runner boundary offline with a short, fragmented 720p stream."""

import itertools
import json
import math
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np

from grader.audio import read_wav
from grader.grade import clocks
from grader.stamp import stamp
from grader.y4m import Video, decode
from runner import host
from runner.build import build
from runner.matrix import POLICY, ROOT, ROWS, Cell
from runner.transport import capture


class Pion(unittest.TestCase):
    def test_capture(self):
        # A one-second clip. The runner reads its counters as the clip ends.
        # Nothing here is graded, so it needs no lock, idle host or warmup.
        with (tempfile.TemporaryDirectory() as directory, patch.object(host, "MAX_WAIT_MS", math.inf),
              patch.dict(POLICY, warmup_s=0, min_idle_pct=0, duration_s=dict(clean=1))):
            build([ROOT / "adapters/webrtc-pion-p2p/run"])
            root = Path(directory)
            raw = root / "raw.y4m"
            subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i",
                            "testsrc2=size=1280x720:rate=30:duration=1", raw], check=True)
            source = root / "source"
            stamp(Video(raw), 10000 * np.sin(np.arange(48000) * 0.1), source)
            for adapter, mode in itertools.product(("webrtc-pion-p2p", "webrtc-pion-mediasdk-p2p"), ("sender", "receiver")):
                with self.subTest(adapter=adapter, mode=mode):
                    work = root / f"{adapter}-{mode}"
                    work.mkdir()
                    cell = Cell(adapter, "bufferbloat", "clean", mode)
                    pins = capture(cell, 1, source, work)
                    self.assertEqual(pins.keys(), set(ROWS[adapter].components))
                    video = Video(work / "video.y4m")
                    audio = read_wav(work / "audio.wav")
                    shown, clock = clocks(work / "timestamps.json", len(video), len(audio))
                    self.assertEqual([decode(video, i) for i in range(len(video))], list(range(30)))
                    self.assertGreaterEqual(len(audio), 48000)
                    self.assertGreater(np.max(audio), 0)
                    self.assertEqual({entry[1:] for entry in shown}, {(1280, 720)})
                    self.assertGreaterEqual(shown[-1].capture_ms, 29 * 1000 / 30)
                    self.assertGreaterEqual(clock[-1], 1000)
                    # The adapter logs hand-off. Only the runner adds the display and speaker.
                    raw = json.loads((work / "evidence/presentation.json").read_text())["raw_timestamps"]
                    graded = json.loads((work / "timestamps.json").read_text())
                    for before, after in zip(raw["audio"], graded["audio"], strict=True):
                        self.assertAlmostEqual(after["capture_ms"] - before["capture_ms"], 30, 5)
                    for before, after in zip(raw["video"], graded["video"], strict=True):
                        self.assertGreater(after["capture_ms"] - before["capture_ms"], 1000 / 60 - 0.01)
                    manifest = json.loads((work / "evidence/adapter.json").read_text())
                    self.assertGreater(manifest["twcc_reports"], 0)
