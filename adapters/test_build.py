"""Short live captures of the A/V adapters that need a build, with every build tool broken."""

import math
import os
import subprocess
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

import numpy as np

from grader.stamp import stamp
from grader.y4m import Video
from runner import host, transport
from runner.build import build
from runner.matrix import POLICY, ROOT, Cell
from runner.test_build import script

SECONDS = 4


class Live(unittest.TestCase):
    def test_captures_build_nothing(self):
        built = [path.parent.name for path in ROOT.glob("adapters/webrtc-*/build")]
        self.assertEqual(len(built), 5)
        build(ROOT / "adapters" / name / "run" for name in built)
        # Nothing here is graded, so it needs no lock, idle host or warmup. A clip this short also proves
        # nothing about the link: Pion gets only half its first seconds across, right at the runner's floor.
        with (tempfile.TemporaryDirectory() as directory, patch.object(host, "MAX_WAIT_MS", math.inf),
              patch.object(transport, "verify", lambda *_: {}), patch.object(transport.presentation, "present", lambda *_: {}),
              patch.dict(POLICY, warmup_s=0, min_idle_pct=0, duration_s={"low-bw": SECONDS})):
            root = Path(directory)
            raw = root / "raw.y4m"
            subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i",
                            f"testsrc2=size=1280x720:rate=30:duration={SECONDS}", raw], check=True)
            stamp(Video(raw), 10000 * np.sin(np.arange(48000 * SECONDS) * 0.1), root / "source")
            # The host log would miss a build that ends within a second.
            for tool in ("bun", "cargo", "cc", "esbuild", "go", "npm", "npx", "rustc"):
                script(root / "broken" / tool, f"echo {tool} ran during a capture >&2; exit 1")

            def record(name):
                work = root / name
                work.mkdir()
                transport.capture(Cell(name, "livetok-parity", "low-bw", "sender"), 1, root / "source", work)

            # esbuild's launcher reads the path of its program from the environment.
            with (patch.dict(os.environ, PATH=f"{root / 'broken'}:{os.environ['PATH']}", ESBUILD_BINARY_PATH=str(root / "broken/esbuild")),
                  ThreadPoolExecutor(len(built)) as pool):
                captures = {name: pool.submit(record, name) for name in built}
            for name, result in captures.items():
                with self.subTest(name):
                    result.result()


if __name__ == "__main__":
    unittest.main()
