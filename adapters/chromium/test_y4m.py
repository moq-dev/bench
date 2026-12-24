"""Read the capture through the production grader's Y4M boundary."""

import io
from pathlib import Path
import struct
import tempfile
import unittest

from grader.y4m import Video, barcode, decode
from . import y4m


class TestCapture(unittest.TestCase):
    def test_native_and_switching(self):
        switching = [(320, 180), (1280, 720), (480, 270), (1280, 720), (320, 180)]
        for sizes in ([(480, 270)], [(320, 180), (480, 270), (320, 180)], [(1280, 720)] * 2, switching):
            with self.subTest(sizes=sizes), tempfile.TemporaryDirectory() as tmp:
                path = Path(tmp) / "video.y4m"
                output = path.open("w+b")
                native = []
                for i, (w, h) in enumerate(sizes):
                    strip = barcode(i, w)[: w * round(h * 36 / 720)]
                    pixels = strip.ljust(w * h, b'Y') + (b'U' * (w * h // 4)) + (b'V' * (w * h // 4))
                    native.append(y4m.append(output, struct.pack('<HH', w, h) + pixels))
                with output:
                    histogram = y4m.finish(output, native)
                self.assertEqual(histogram, {f"{w}x{h}": sizes.count((w, h)) for w, h in sizes})
                video = Video(path)
                self.assertEqual(native, sizes)
                width, height = max(sizes)
                self.assertEqual((video.width, video.height), (width, height))
                self.assertEqual([decode(video, i) for i in range(len(video))], list(range(len(sizes))))
                for frame in video:
                    chroma = width * height // 4
                    self.assertEqual(frame[width * height:].tobytes(), b'U' * chroma + b'V' * chroma)

    def test_bad_geometry_or_length(self):
        for w, h, count in [(321, 180, 86670), (320, 180, 86399), (0, 0, 0), (1282, 720, 1384560)]:
            with self.assertRaises(ValueError):
                y4m.append(io.BytesIO(), struct.pack('<HH', w, h) + bytes(count))

    def test_total_loss(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "empty.y4m"
            with path.open("w+b") as output:
                self.assertEqual(y4m.finish(output, []), {})
            self.assertEqual(len(Video(path)), 0)

    def test_below_grader_minimum(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "small.y4m"
            with path.open("w+b") as output:
                size = y4m.append(output, struct.pack('<HH', 160, 90) + bytes(160 * 90 * 3 // 2))
                counts = y4m.finish(output, [size])
            self.assertEqual(counts, {"160x90": 1})
            video = Video(path)
            self.assertEqual((video.width, video.height, len(video)), (320, 180, 1))

    def test_ladder_top(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "ladder.y4m"
            with path.open("w+b") as output:
                low = struct.pack('<HH', 320, 176) + b'Y' * (320 * 176) + b'U' * (160 * 88) + b'V' * (160 * 88)
                sizes = [y4m.append(output, low) for _ in range(2)]
                self.assertEqual(y4m.finish(output, sizes, y4m.LARGEST), {"320x176": 2})
            video = Video(path)
            self.assertEqual((video.width, video.height, len(video)), (1280, 720, 2))
            chroma = 1280 * 720 // 4
            for frame in video:
                self.assertEqual(frame.tobytes(), b'Y' * (1280 * 720) + b'U' * chroma + b'V' * chroma)

    def test_odd_layer(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "odd.y4m"
            pixels = b'Y' * (240 * 135) + b'U' * 8160 + b'V' * 8160
            with path.open("w+b") as output:
                size = y4m.append(output, struct.pack('<HH', 240, 135) + pixels)
                counts = y4m.finish(output, [size])
            self.assertEqual(counts, {"240x135": 1})
            video = Video(path)
            self.assertEqual((video.width, video.height), (240, 136))
            self.assertEqual(video[0].tobytes(), b'Y' * (240 * 136) + b'U' * 8160 + b'V' * 8160)
