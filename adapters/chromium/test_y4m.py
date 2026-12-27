"""Read the capture through the production grader's Y4M boundary."""

import io
from pathlib import Path
import random
import struct
import tempfile
import unittest

from PIL import Image

from grader.y4m import Video, barcode, decode
from . import y4m


def i420(width, height, luma):
    """Wrap a luma plane as the worker posts it, over chroma of all U then all V."""
    chroma = ((width + 1) // 2) * ((height + 1) // 2)
    return struct.pack('<HH', width, height) + luma + b'U' * chroma + b'V' * chroma


class TestCapture(unittest.TestCase):
    def capture(self, frames):
        """Write frames like an adapter, and return their histogram and what the grader reads."""
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        path = Path(directory.name) / "video.y4m"
        with path.open("w+b") as output:
            histogram = y4m.finish(output, [y4m.append(output, frame) for frame in frames])
        video = Video(path)
        self.assertEqual((video.width, video.height, len(video)), (1280, 720, len(frames)))
        return histogram, video

    def test_every_size_fills_the_canvas(self):
        # An odd layer, one with another aspect and one under the reader's own minimum included.
        sizes = [(320, 180), (1280, 720), (480, 270), (240, 135), (320, 176), (160, 90), (1280, 720), (320, 180)]
        frames = []
        for i, (w, h) in enumerate(sizes):
            source = Image.frombytes("L", (1280, 720), barcode(i, 1280).ljust(1280 * 720, b'Y'))
            frames.append(i420(w, h, source.resize((w, h), Image.Resampling.BILINEAR).tobytes()))
        histogram, video = self.capture(frames)
        self.assertEqual(histogram, {f"{w}x{h}": sizes.count((w, h)) for w, h in sizes})
        self.assertEqual([decode(video, i) for i in range(len(video))], list(range(len(sizes))))
        chroma = 1280 * 720 // 4
        for frame in video:
            self.assertEqual(frame[1280 * 720:].tobytes(), b'U' * chroma + b'V' * chroma)
        self.assertEqual(video[1].tobytes(), frames[1][4:])

    def test_a_picture_scores_alike_whatever_else_was_captured(self):
        # A capture that never reached 720p used to keep a small file, for the grader to enlarge.
        low = i420(320, 180, random.Random(1).randbytes(320 * 180))
        _, alone = self.capture([low])
        _, beside = self.capture([low, i420(1280, 720, bytes(1280 * 720))])
        self.assertEqual(alone[0].tobytes(), beside[0].tobytes())

    def test_enlarges_like_a_screen(self):
        # Linear sampling at pixel centers, as GPU textures define it. No overshoot past the source's 0 and 200.
        _, video = self.capture([i420(320, 180, (bytes(160) + b'\xc8' * 160) * 180)])
        row = video[0][360 * 1280 + 636 : 360 * 1280 + 644].tolist()
        self.assertEqual(row, [0, 0, 25, 75, 125, 175, 200, 200])

    def test_bad_geometry_or_length(self):
        for w, h, count in [(321, 180, 86670), (320, 180, 86399), (0, 0, 0), (1282, 720, 1384560)]:
            with self.assertRaises(ValueError):
                y4m.append(io.BytesIO(), struct.pack('<HH', w, h) + bytes(count))

    def test_total_loss(self):
        self.assertEqual(self.capture([])[0], {})
