"""Exercise both rows through the runner boundary offline, with a short stream."""

import json
import math
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np

import adapter
from grader.audio import read_wav
from grader.grade import clocks
from grader.stamp import stamp
from grader.y4m import Video, decode
from runner import host
from runner.matrix import POLICY, Cell
from runner.transport import capture

GROUPS = {"clean": "bufferbloat", "low-bw": "livetok-parity"}


class Clock(unittest.TestCase):
    def test_wall_step(self):
        self.assertEqual(adapter.monotonic(1500, [(1000, 10), (2000, 1010)]), 510)
        with self.assertRaisesRegex(ValueError, "wall clock stepped"):
            adapter.monotonic(1500, [(1000, 10), (2000, 990)])


class Ladder(unittest.TestCase):
    def test_reports_only_what_was_sent(self):
        catalog = {"video": {"renditions": {
            "0.avc3": dict(codec="avc3.42c020", codedWidth=1280, codedHeight=720),
            "video/low": dict(codec="avc3.42c00d", codedWidth=320, codedHeight=180)}}}
        final = {"renditions": {"0.avc3": dict(bitrate=1), "video/low": dict(frames=3, bytes=9)}}
        observed = adapter.ladder(final, catalog)
        self.assertEqual([entry["name"] for entry in observed["catalog_renditions"]], ["video/low", "0.avc3"])
        self.assertEqual(observed["active_renditions"], [dict(name="video/low", frames_sent=3, bytes_sent=9)])


class Decoded(unittest.TestCase):
    def frames(self, *sizes):
        return [dict(index=index, width=width, height=height) for index, (width, height) in enumerate(sizes)]

    def video(self, frames, width=1280, height=720):
        return type("Y4M", (SimpleNamespace,), {"__len__": lambda self: frames})(width=width, height=height)

    def test_scaled_pictures_keep_their_decoded_size(self):
        sizes = [(320, 180), (640, 360), (1280, 720)]
        self.assertEqual(adapter.decoded(self.frames(*sizes), self.video(3), True), sizes)

    def test_an_unlogged_size_is_the_files(self):
        self.assertEqual(adapter.decoded([dict(index=0)], self.video(1, 320, 180), True), [(320, 180)])

    def test_rejects_what_cannot_be_matched(self):
        whole = self.frames((1280, 720), (320, 180))
        with self.assertRaisesRegex(ValueError, "do not match"):
            adapter.decoded(whole, self.video(3), True)
        with self.assertRaisesRegex(ValueError, "do not match"):
            adapter.decoded(whole[::-1], self.video(2), True)
        with self.assertRaisesRegex(ValueError, "only some"):
            adapter.decoded([whole[0], dict(index=1)], self.video(2), True)
        with self.assertRaisesRegex(ValueError, "tops out"):
            adapter.decoded(whole, self.video(2, 640, 360), True)


class Live(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # Nothing here is graded, so it needs no lock, idle host or warmup.
        cls.enterClassContext(patch.dict(POLICY, warmup_s=0, min_idle_pct=0))
        cls.enterClassContext(patch.object(host, "MAX_WAIT_MS", math.inf))
        cls.root = Path(cls.enterClassContext(tempfile.TemporaryDirectory()))
        raw = cls.root / "raw.y4m"
        subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i",
                        "testsrc2=size=1280x720:rate=30:duration=2", raw], check=True)
        stamp(Video(raw), 10000 * np.sin(np.arange(96000) * 0.1), cls.root / "source")

    def capture(self, row, scenario, mode):
        work = self.root / f"{row}-{scenario}-{mode}"
        work.mkdir()
        capture(Cell(row, GROUPS[scenario], scenario, mode), 1, self.root / "source", work)
        video, audio = Video(work / "video.y4m"), read_wav(work / "audio.wav")
        shown, _ = clocks(work / "timestamps.json", len(video), len(audio))
        # The adapter logs hand-off. Only the runner adds the display and speaker.
        raw = json.loads((work / "evidence/presentation.json").read_text())["raw_timestamps"]
        player = json.loads((work / "evidence/adapter.json").read_text())["player"]
        self.assertEqual(len(raw["video"]), player["video"]["frames"])
        self.assertLess(raw["video"][0]["capture_ms"], shown[0].capture_ms + raw["origin_ms"])
        frames = [decode(video, index) for index in range(len(video))]
        return frames, audio, shown, json.loads((work / "evidence/adapter.json").read_text())

    def test_clean(self):
        for row in ("moq-native-direct", "moq-native-relay"):
            for mode in ("sender", "receiver"):
                with self.subTest(row=row, mode=mode):
                    frames, audio, shown, manifest = self.capture(row, "clean", mode)
                    # A busy host may cost late frames, which only the Clean gate grades.
                    self.assertEqual(frames, sorted(set(frames)))
                    self.assertEqual(frames[-1], 59)
                    self.assertEqual({entry[1:] for entry in shown}, {(1280, 720)})
                    self.assertGreaterEqual(len(audio), 96000)
                    self.assertGreater(np.max(audio), 0)
                    self.assertEqual(manifest["topology"], row.rsplit("-", 1)[1])

    def test_drain(self):
        """The publisher must outlive what a slow link still queues when its files end."""
        for mode in ("sender", "receiver"):
            with self.subTest(mode=mode):
                frames, audio, _, _ = self.capture("moq-native-direct", "low-bw", mode)
                self.assertEqual(frames[-1], 59)
                self.assertGreaterEqual(len(audio), 96000)


if __name__ == "__main__":
    unittest.main()
