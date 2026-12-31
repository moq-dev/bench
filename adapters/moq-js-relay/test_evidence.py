"""Fail closed on ambiguous relay metrics, silent encoders and a missing send estimate."""

import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent))

from adapters.moq_relay import egress  # noqa: E402
from evidence import active, encoded, estimates, offered  # noqa: E402
from browser import sent  # noqa: E402


def report(audio=10, rate=None, **video):
    renditions = {f"video/{name}": {"frames": size and 3, "bytes": size} for name, size in video.items()}
    return {"transport": {"rate": rate}, "renditions": renditions | {"audio": {"frames": audio and 1, "bytes": audio}}}


class Evidence(unittest.TestCase):
    def test_all_uplink_rungs_and_audio_target(self):
        final = report(low=10, mid=40, high=100, rate=700000)
        final["renditions"]["audio"]["bitrate"] = 41000
        manifest = sent(SimpleNamespace(mode="sender"), dict(encoder="test", reports=[final]))
        self.assertEqual(manifest["encoded_bytes"]["up"], 160)
        self.assertEqual(manifest["audio_bitrate_bps"], 41000)
        self.assertEqual([entry["name"] for entry in active(final)], ["video/low", "video/mid", "video/high"])

    def test_relay_direction(self):
        sent = 'moq_relay_bytes_total{tier="",role="publisher"} 121\n'
        other = ('moq_relay_bytes_total{tier="",role="subscriber"} 400\n'
                 'moq_relay_wire_tx_bytes_total{tier=""} 490\n')
        self.assertEqual(egress(other + sent), 121)
        for invalid in (other, sent * 2, sent.replace("121", "0")):
            with self.assertRaises(ValueError):
                egress(invalid)

    def test_encoder_bytes(self):
        # An unselected rung is still advertised but never encodes.
        final = report(low=0, high=120)
        self.assertEqual(encoded(final), 130)
        self.assertEqual(active(final), [{"name": "video/high", "frames_sent": 3, "bytes_sent": 120}])
        for silent in (report(low=0, high=0), report(audio=0, high=120)):
            with self.assertRaises(ValueError):
                encoded(silent)

    def test_send_estimates(self):
        self.assertEqual(estimates([report(high=1), report(high=1, rate=700000)]), [700000])
        with self.assertRaisesRegex(ValueError, "no send estimate"):
            estimates([report(high=1)])

    def test_ladder_order(self):
        rungs = [{"width": 320 * scale, "height": 180 * scale} for scale in (4, 1, 2)]
        self.assertEqual([rung["height"] for rung in offered(rungs)], [180, 360, 720])

    def test_page_wires_bounded_delay_and_runtime_bounds(self):
        page = (Path(__file__).with_name("page.js")).read_text()
        self.assertIn("Watch.Clock.Duration.millis(fixed)", page)
        self.assertIn("min: Watch.Clock.Duration.millis(minLatencyMs)", page)
        self.assertIn("max: Watch.Clock.Duration.millis(maxLatencyMs)", page)
        self.assertIn("player.sync.in.delay.peek()", page)
        self.assertIn("Math.max(minLatencyMs ?? 0, maxLatencyMs ?? 0)", page)


if __name__ == "__main__":
    unittest.main()
