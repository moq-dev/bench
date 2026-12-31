"""Exercise the staged QMux WebSocket row across real Linux netem namespaces."""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


@unittest.skipUnless(sys.platform == "linux", "requires Linux namespaces")
class Live(unittest.TestCase):
    def test_clean_and_receiver_impairment(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "run"
            env = os.environ | {"BENCH_AV_EPOCH": "2"}
            subprocess.run(
                [sys.executable, "-m", "runner", str(output), "--adapter", "moq-js-ws",
                 "--scenario", "av-bloat", "--mode", "receiver", "--seed", "1"],
                check=True, env=env,
            )
            for scenario in ("clean", "av-bloat"):
                path = output / "moq-js-ws" / "bufferbloat" / scenario / "receiver" / "1"
                manifest = json.loads((path / "adapter.json").read_text())
                self.assertEqual(manifest["transport"], "websocket-tcp")
                self.assertTrue(any(session["transport"] == "websocket" for session in manifest["relay_sessions"]))
                self.assertEqual(json.loads((path / "impairment.report.json").read_text())["backend"], "linux-netem")
