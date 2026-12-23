"""Fail closed on ambiguous relay metrics, missing layer counters and early audio."""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from evidence import active, downstream, offered, trim, upstream  # noqa: E402

OPUS = {"bytes": 10, "catalog": {"codec": "opus"}}


def layer(name, frames, size, codec="avc1.4D401F"):
    return {"name": name, "frames": frames, "bytes": size, "catalog": {"codec": codec}}


class Evidence(unittest.TestCase):
    def test_relay_direction(self):
        subscriber = 'moq_relay_bytes_total{tier="",role="subscriber"} 121\n'
        other = ('moq_relay_bytes_total{tier="",role="publisher"} 400\n'
                 'moq_relay_wire_tx_bytes_total{tier=""} 490\n')
        self.assertEqual(downstream(other + subscriber), 121)
        for invalid in (other, subscriber * 2, subscriber.replace("121", "0")):
            with self.assertRaises(ValueError):
                downstream(invalid)

    def test_encoder_bytes(self):
        # An unselected rung is still advertised but never encodes.
        layers = [layer("video/180", 0, 0), layer("video/720", 3, 120, "avc3.4D401F")]
        self.assertEqual(upstream(layers, OPUS), 130)
        self.assertEqual(active(layers), [{"name": "video/720", "frames_sent": 3, "bytes_sent": 120}])
        for video, audio in ((layers[:1], OPUS), (layers, OPUS | {"bytes": 0}), (layers, {"catalog": {"codec": "opus"}}),
                             (layers, layer("audio", 1, 10, "mp4a.40.2")), ([layer("video/720", 3, 120, "vp8")], OPUS)):
            with self.assertRaises(ValueError):
                upstream(video, audio)

    def test_ladder_order(self):
        rungs = [{"width": 320 * scale, "height": 180 * scale} for scale in (4, 1, 2)]
        self.assertEqual([rung["height"] for rung in offered(rungs)], [180, 360, 720])

    def test_audio_starts_at_origin(self):
        marks = [{"sample": 0, "capture_ms": 100}, {"sample": 480, "capture_ms": 200}]
        self.assertEqual(trim(marks, 960, 105, 48000),
                         (240, [{"sample": 0, "capture_ms": 105}, {"sample": 240, "capture_ms": 200}]))
        # The whole first segment played before the source began.
        self.assertEqual(trim(marks, 960, 150, 48000), (480, [{"sample": 0, "capture_ms": 200}]))
        self.assertEqual(trim(marks, 960, 90, 48000), (0, marks))
        with self.assertRaises(ValueError):
            trim(marks, 960, 300, 48000)
