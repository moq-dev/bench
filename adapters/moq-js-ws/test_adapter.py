"""Unit contracts for the staged QMux WebSocket playback arm."""

import os
import sys
import unittest
from pathlib import Path

os.environ.setdefault("BENCH_AV_EPOCH", "2")
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from runner.matrix import ROWS, matrix  # noqa: E402


class MoqJsWebSocket(unittest.TestCase):
    def test_row_is_receiver_only_and_scoped_to_epoch_two_profiles(self):
        row = ROWS["moq-js-ws"]
        self.assertEqual(row.transport, "websocket-tcp")
        self.assertEqual(row.topology, "playback-relay")
        self.assertEqual(row.peer_transport, "webtransport")
        self.assertEqual({(cell.scenario, cell.mode) for cell in matrix() if cell.adapter == "moq-js-ws"},
                         {(scenario, "receiver") for scenario in ("clean", "av-bloat", "cellular-step")})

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


if __name__ == "__main__":
    unittest.main()
