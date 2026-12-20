"""Read the capture through the production grader's Y4M boundary."""

import io
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import unittest

from grader.y4m import Video, barcode, decode
from . import y4m


class TestCapture(unittest.TestCase):
    def test_native_and_switching(self):
        for sizes in ([(480, 270)], [(320, 180), (480, 270), (320, 180)]):
            with self.subTest(sizes=sizes), tempfile.TemporaryDirectory() as tmp:
                frames = io.BytesIO()
                native = []
                for i, (w, h) in enumerate(sizes):
                    strip = barcode(i, w)[: w * round(h * 36 / 720)]
                    pixels = strip.ljust(w * h, b'Y') + (b'U' * (w * h // 4)) + (b'V' * (w * h // 4))
                    native.append(y4m.append(frames, struct.pack('<HH', w, h) + pixels))
                path = Path(tmp) / "video.y4m"
                with path.open("wb") as output:
                    histogram = y4m.finish(frames, native, output)
                self.assertEqual(histogram, {f"{w}x{h}": sizes.count((w, h)) for w, h in sizes})
                video = Video(path)
                self.assertEqual(native, sizes)
                self.assertEqual((video.width, video.height), (480, 270))
                self.assertEqual([decode(video, i) for i in range(len(video))], list(range(len(sizes))))
                for frame in video:
                    self.assertEqual(frame[480 * 270:].tobytes(), b'U' * 32400 + b'V' * 32400)

    def test_bad_geometry_or_length(self):
        for w, h, count in [(321, 180, 86670), (320, 180, 86399), (0, 0, 0), (1282, 720, 1384560)]:
            with self.assertRaises(ValueError):
                y4m.append(io.BytesIO(), struct.pack('<HH', w, h) + bytes(count))

    def test_total_loss(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "empty.y4m"
            with path.open("wb") as output:
                self.assertEqual(y4m.finish(io.BytesIO(), [], output), {})
            self.assertEqual(len(Video(path)), 0)

    def test_below_grader_minimum(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "small.y4m"
            with path.open("wb") as output:
                counts = y4m.finish(io.BytesIO(bytes(160 * 90 * 3 // 2)), [(160, 90)], output)
            self.assertEqual(counts, {"160x90": 1})
            video = Video(path)
            self.assertEqual((video.width, video.height, len(video)), (320, 180, 1))

    def test_odd_layer(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "odd.y4m"
            frames = io.BytesIO()
            pixels = b'Y' * (240 * 135) + b'U' * 8160 + b'V' * 8160
            size = y4m.append(frames, struct.pack('<HH', 240, 135) + pixels)
            with path.open("wb") as output:
                counts = y4m.finish(frames, [size], output)
            self.assertEqual(counts, {"240x135": 1})
            video = Video(path)
            self.assertEqual((video.width, video.height), (240, 136))
            self.assertEqual(video[0].tobytes(), b'Y' * (240 * 136) + b'U' * 8160 + b'V' * 8160)

    def test_shared_writer_does_not_promote_sub_720p(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "shared.y4m"
            payload = struct.pack("<HH", 320, 180) + bytes(320 * 180 + 2 * 160 * 90)
            writer = subprocess.run(
                [sys.executable, str(Path(__file__).with_name("y4m.py")), "--output", str(path)],
                input=struct.pack("<I", len(payload)) + payload,
                check=True,
                capture_output=True,
            )
            self.assertIn(b'"320x180": 1', writer.stdout)
            video = Video(path)
            self.assertEqual((video.width, video.height), (320, 180))
            self.assertNotEqual((video.width, video.height), (1280, 720))
