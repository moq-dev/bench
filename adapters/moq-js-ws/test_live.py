"""Exercise the staged QMux WebSocket row across real Linux netem namespaces."""

import json
import math
import subprocess
import sys
import tempfile
import tomllib
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np
import tomli_w

from adapters.live_slots import live_slot
from grader.stamp import stamp
from grader.y4m import Video
from runner import host, transport
from runner.build_test_helpers import built
from runner.matrix import POLICY, ROOT, Cell
from runner.netns import duration


class ShortCell(Cell):
    """Keep every impairment step inside the short live-test fixture."""

    def profile(self, seed):
        profile = tomllib.loads(super().profile(seed))
        for step in profile.get(self.direction, {}).get("steps", ()):
            step["at"] = f"{duration(step['at']) / 10:g}s"
        return tomli_w.dumps(profile)


@unittest.skipUnless(sys.platform == "linux", "requires Linux namespaces")
class Live(unittest.TestCase):
    def test_clean_and_receiver_impairment(self):
        seconds = 4
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            raw = root / "raw.y4m"
            subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i",
                            f"testsrc2=size=1280x720:rate=30:duration={seconds}", raw], check=True)
            source = root / "source"
            stamp(Video(raw), 10000 * np.sin(np.arange(48000 * seconds) * 0.1), source)

            with (patch.dict(POLICY, warmup_s=0, min_idle_pct=0,
                             duration_s={"clean": seconds, "av-bloat": seconds}),
                  patch.object(host, "MAX_WAIT_MS", math.inf),
                  patch.object(transport, "WIRE_GAP_MS", math.inf),
                  built([ROOT / "adapters/moq-js-ws/run"])):
                for scenario in ("clean", "av-bloat"):
                    cell = ShortCell("moq-js-ws", "bufferbloat", scenario, "receiver")
                    work = root / scenario
                    work.mkdir()
                    with live_slot("browser"):
                        transport.capture(cell, 1, source, work)

                    manifest = json.loads((work / "evidence/adapter.json").read_text())
                    self.assertEqual(manifest["transport"], "websocket-tcp")
                    self.assertTrue(any(session["transport"] == "websocket"
                                        for session in manifest["relay_sessions"]))
                    report = json.loads((work / "evidence/impairment.report.json").read_text())
                    self.assertEqual(report["backend"], "linux-netem")
