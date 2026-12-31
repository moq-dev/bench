"""Unit contracts for the staged QMux WebSocket playback arm."""

import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("BENCH_AV_EPOCH", "2")
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from runner import transport  # noqa: E402
from runner.matrix import Cell, ROWS, matrix  # noqa: E402


class MoqJsWebSocket(unittest.TestCase):
    def test_row_is_receiver_only_and_scoped_to_epoch_two_profiles(self):
        row = ROWS["moq-js-ws"]
        self.assertEqual(row.transport, "websocket-tcp")
        self.assertEqual(row.topology, "playback-relay")
        self.assertEqual(row.peer_transport, "webtransport")
        self.assertEqual({(cell.scenario, cell.mode) for cell in matrix() if cell.adapter == "moq-js-ws"},
                         {(scenario, "receiver") for scenario in ("clean", "av-bloat", "cellular-step", "tcp-bloat")})

    def test_page_requires_the_runtime_websocket_transport(self):
        page = (ROOT / "adapters/moq-js-relay/page.js").read_text()
        self.assertIn('webtransport: websocket ? false', page)
        self.assertIn('websocket: websocket ? {}', page)
        self.assertIn('transport !== expected', page)
        self.assertIn('transport === "websocket" ? "websocket-tcp"', page)

    def test_relay_entrypoint_uses_a_shared_bundle(self):
        run = (ROOT / "adapters/moq-js-ws/run").read_text()
        build = (ROOT / "adapters/moq-js-ws/build").read_text()
        self.assertIn("BENCH_MOQ_JS_WS=1", run)
        self.assertIn("../moq-js-relay/run", run)
        self.assertIn("../moq-js-relay/build", build)

    def test_websocket_sessions_are_required_on_the_peer(self):
        cell = Cell("moq-js-ws", "bufferbloat", "clean", "receiver")
        peer = dict(adapter="moq-js-ws", mode="receiver", topology="playback-relay",
                    transport="webtransport",
                    versions={"moq": transport.MOQ_REV, "moq-relay": transport.MOQ_REV,
                              "chromium": "145.0.0.1"},
                    encoder="WebCodecs VideoEncoder", audio_bitrate_bps=32000, opus_mode=None,
                    ladder={"active_renditions": []}, encoded_bytes={"down": 100}, server_pid=1,
                    relay_sessions=[{"transport": "websocket", "remote": "10.231.0.1:4000"}])
        transport.verify_role(cell, "peer", peer)
        for sessions in (None, [], [{"transport": "quic", "remote": "10.231.0.1:4000"}]):
            bad = dict(peer)
            if sessions is None:
                del bad["relay_sessions"]
            else:
                bad["relay_sessions"] = sessions
            with self.subTest(sessions=sessions), self.assertRaises(ValueError):
                transport.verify_role(cell, "peer", bad)

    def test_websocket_sessions_cannot_be_reported_by_the_impaired_role(self):
        cell = Cell("moq-js-ws", "bufferbloat", "clean", "receiver")
        impaired = dict(adapter="moq-js-ws", mode="receiver", topology="playback-relay",
                        transport="websocket-tcp", versions={"moq": transport.MOQ_REV,
                        "chromium": "145.0.0.1"}, video_codec="h264", audio_codec="opus",
                        decoder="libavcodec", decoded_sizes={"1280x720": 1},
                        ladder={"catalog_renditions": []})
        transport.verify_role(cell, "impaired", impaired)
        impaired["relay_sessions"] = [{"transport": "websocket", "remote": "10.231.0.1:4000"}]
        with self.assertRaisesRegex(ValueError, "cannot report these fields"):
            transport.verify_role(cell, "impaired", impaired)

    def test_websocket_session_peer_must_match_kernel_flow(self):
        cell = Cell("moq-js-ws", "bufferbloat", "clean", "receiver")
        flow = dict(local="10.231.0.1:4000", remote="10.231.0.2:5000", interface="veth-a",
                    protocol="tcp", established=True, up=100, down=1000)
        peer = dict(adapter="moq-js-ws", mode="receiver", topology="playback-relay",
                    transport="webtransport", versions={"moq": transport.MOQ_REV,
                    "moq-relay": transport.MOQ_REV, "chromium": "145.0.0.1"},
                    encoder="WebCodecs VideoEncoder", audio_bitrate_bps=32000, opus_mode=None,
                    ladder={"active_renditions": []}, encoded_bytes={"down": 100}, server_pid=1,
                    relay_sessions=[{"transport": "websocket", "remote": flow["local"]}], hop={"local": flow["local"], "remote": flow["remote"]})
        impaired = dict(adapter="moq-js-ws", mode="receiver", topology="playback-relay",
                        transport="websocket-tcp", versions={"moq": transport.MOQ_REV,
                        "chromium": "145.0.0.1"}, video_codec="h264", audio_codec="opus",
                        decoder="libavcodec", decoded_sizes={"1280x720": 1},
                        h264_profile="42e01f", hop={"local": flow["local"], "remote": flow["remote"]})
        manifest = peer | impaired | {"transport": "websocket-tcp", "versions": peer["versions"] | impaired["versions"],
                                     "peer": peer}
        report = dict(backend="linux-netem", profile="near-zero", seed=1, origin_ms=5000,
                      pids={"impaired": 2, "peer": 3},
                      flows=[flow], up={"bytes": 100}, down={"bytes": 1000}, steps=[], snapshots=[
                          {"up": {"qdiscs": [{}, {"options": {"seed": 1}}]},
                           "down": {"qdiscs": [{}, {"options": {"seed": 1}}]}}], scored=[])
        with patch.object(transport.simulcast, "verify", return_value=0), \
             patch.object(transport, "scored", return_value={}):
            transport.verify(cell, 1, manifest, report, {"origin_ms": 5000})
            bad_sessions = [{"transport": "websocket", "remote": "10.231.0.2:5000"}]
            peer["relay_sessions"] = bad_sessions
            manifest["relay_sessions"] = bad_sessions
            with self.assertRaisesRegex(ValueError, "accepted WebSocket peer socket"):
                transport.verify(cell, 1, manifest, report, {"origin_ms": 5000})


if __name__ == "__main__":
    unittest.main()
