"""Capture both SFUs and every A/V adapter with a build script, with build tools disabled."""

import math
import subprocess
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

import numpy as np

from adapters.live_slots import live_slot, pool_size
from grader.stamp import stamp
from grader.y4m import Video
from runner import host, transport
from runner.matrix import POLICY, ROOT, Cell
from runner.test_build import built

SECONDS = 4


class Live(unittest.TestCase):
    def test_captures_build_nothing(self):
        names = {path.parent.name for path in ROOT.glob("adapters/*/build")
                 if not path.parent.name.startswith("voice-")}
        self.assertLessEqual({"webrtc-mediasoup-sfu", "moq-js-direct", "moq-js-relay"}, names)
        names.add("webrtc-livekit-sfu")  # The shell supplies its prebuilt browser SDK.
        # Nothing here is graded, so it needs no lock, idle host or warmup. A clip this short also proves
        # nothing about the link.
        with (tempfile.TemporaryDirectory() as directory, patch.object(host, "MAX_WAIT_MS", math.inf),
              patch.object(transport, "verify", lambda *_args, **_kwargs: {}), patch.object(transport.presentation, "present", lambda *_: {}),
              patch.dict(POLICY, warmup_s=0, min_idle_pct=0, duration_s={"low-bw": SECONDS})):
            root = Path(directory)
            raw = root / "raw.y4m"
            subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i",
                            f"testsrc2=size=1280x720:rate=30:duration={SECONDS}", raw], check=True)
            stamp(Video(raw), 10000 * np.sin(np.arange(48000 * SECONDS) * 0.1), root / "source")

            def record(name):
                work = root / name
                work.mkdir()
                with live_slot("browser"):
                    transport.capture(Cell(name, "livetok-parity", "low-bw", "sender"), 1, root / "source", work)

            with (built(ROOT / "adapters" / name / "run" for name in names),
                  ThreadPoolExecutor(min(len(names), pool_size("browser"), 8)) as pool):
                captures = {name: pool.submit(record, name) for name in names}
            for name, result in captures.items():
                with self.subTest(name):
                    result.result()


if __name__ == "__main__":
    unittest.main()
