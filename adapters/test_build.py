"""Check the MoQ JS build cache, then capture both SFUs and every A/V adapter with a build script, with build tools disabled."""

import math
import os
import shutil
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


class Cache(unittest.TestCase):
    """Run the real script against a small MoQ checkout and a Bun that records each bundle."""

    BUN = """#!/usr/bin/env bash
set -euo pipefail
case $1 in
  --revision) echo "${BUN_REVISION:-1}" ;;
  build) touch "${@: -1}/agent.js" ;;
  -e) printf 1.0 ;;
  *)
    echo bundled >> "$BUN_LOG"
    [[ ! -e $BUN_FAIL ]]
    mkdir -p "$2/${3%%=*}"
    cat bench/browser/page/media.ts js/source.ts node_modules/dep/index.js js/libav/dist/libav.wasm > "$2/${3%%=*}/media.js" ;;
esac
"""

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.bench, self.src, self.modules = (self.root / name for name in ("bench", "moq", "modules"))
        for name in ("moq-js-relay", "voice-moq-js"):
            shutil.copytree(ROOT / "adapters" / name, self.bench / "adapters" / name,
                            ignore=shutil.ignore_patterns("__pycache__"))
        self.write(self.bench / "adapters/chromium/speaker.mjs", "speaker")
        shutil.copy2(ROOT / "adapters/moq-js-build", self.bench / "adapters")
        for name in ("js/source.ts", "js/libav/index.ts", "patches/a.patch", "package.json", "bun.lock",
                     "bench/browser/build.ts", "bench/browser/page/media.ts", "test/interop/clients/js-native/a.ts"):
            self.write(self.src / name, "one")
        self.write(self.modules / "node_modules/dep/index.js", "one")
        self.write(self.root / "libav/libav.wasm", "one")
        bun = self.write(self.root / "bin/bun", self.BUN)
        bun.chmod(0o755)
        self.log = self.write(self.root / "log", "")
        self.env = os.environ | dict(
            PATH=f"{bun.parent}:{os.environ['PATH']}", BUN_LOG=str(self.log), BUN_FAIL=str(self.root / "fail"),
            BENCH_MOQ_SRC=str(self.src), BENCH_MOQ_MODULES=str(self.modules),
            BENCH_MOQ_LIBAV=str(self.root / "libav"), BENCH_MOQ_REVISION="unpinned")

    def write(self, path, text):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        return path

    def build(self, name="moq-js-relay", **env):
        """Build once and count the bundles made."""
        before = len(self.log.read_text().splitlines())
        subprocess.run([self.bench / "adapters" / name / "build"], check=True, env=self.env | env,
                       capture_output=True, text=True)
        return len(self.log.read_text().splitlines()) - before

    def page(self, name="moq-js-relay"):
        return self.bench / ".tmp" / name / "page.js"

    def test_reuses_an_unchanged_build(self):
        for name in ("moq-js-relay", "voice-moq-js"):
            with self.subTest(name):
                self.assertEqual(self.build(name), 1)
                built = self.page(name).stat()
                # Neither timestamps nor Python's caches are inputs.
                os.utime(self.src / "js/source.ts", (0, 0))
                self.write(self.bench / "adapters" / name / "__pycache__/a.pyc", "cache")
                self.assertEqual(self.build(name), 0)
                self.assertEqual(self.page(name).stat(), built)
                shutil.rmtree(self.page(name).parent)
                self.assertEqual(self.build(name), 1)
        self.assertEqual([path.name for path in (self.bench / ".tmp").iterdir() if path.is_dir()
                          and path.name not in ("moq-js-relay", "voice-moq-js")], [])

    def test_rebuilds_when_an_input_changes(self):
        self.build()
        adapters = self.bench / "adapters"
        for path in (self.src / "js/source.ts", self.src / "patches/a.patch", self.src / "bench/browser/build.ts",
                     self.src / "test/interop/clients/js-native/a.ts", self.modules / "node_modules/dep/index.js",
                     self.root / "libav/libav.wasm", adapters / "chromium/speaker.mjs", adapters / "moq-js-build",
                     adapters / "moq-js-relay/page.js"):
            with self.subTest(path=path.relative_to(self.root)):
                with path.open("a") as file:
                    file.write("\n# two\n")
                self.assertEqual((self.build(), self.build()), (1, 0))
        self.assertIn("one\n# two", self.page().read_text())
        # Another checkout with the same "unpinned" revision, another revision and another Bun.
        shutil.copytree(self.src, self.root / "other")
        self.write(self.root / "other/js/source.ts", "other")
        for env in (dict(BENCH_MOQ_SRC=str(self.root / "other")), dict(BENCH_MOQ_REVISION="abc"), dict(BUN_REVISION="2")):
            with self.subTest(env=env):
                self.assertEqual((self.build(**env), self.build(**env)), (1, 0))

    def test_a_failed_build_keeps_the_last_one(self):
        self.build()
        built = self.page().read_text()
        self.write(self.src / "js/source.ts", "two")
        fail = self.write(self.root / "fail", "")
        with self.assertRaises(subprocess.CalledProcessError):
            self.build()
        self.assertEqual(self.page().read_text(), built)
        fail.unlink()
        self.assertEqual(self.build(), 1)
        self.assertNotEqual(self.page().read_text(), built)

    def test_overridden_checkouts_need_their_own_modules(self):
        with self.assertRaises(subprocess.CalledProcessError) as raised:
            self.build(BENCH_MOQ_MODULES=str(self.src))
        self.assertIn("bun install", raised.exception.stderr)
        self.write(self.modules / "bun.lock", "another")
        with self.assertRaises(subprocess.CalledProcessError) as raised:
            self.build()
        self.assertIn("another lockfile", raised.exception.stderr)
        self.write(self.modules / "bun.lock", "one")
        self.assertEqual(self.build(), 1)

    def test_path_override_with_workspace_node_modules_symlinks(self):
        override = self.root / "override"
        shutil.copytree(self.src, override, symlinks=True)
        shutil.copytree(self.modules / "node_modules", override / "node_modules", symlinks=True)
        (override / "js/workspace/node_modules").parent.mkdir(parents=True)
        (override / "js/workspace/node_modules").symlink_to(override / "node_modules")
        settings = dict(BENCH_MOQ_SRC=str(override), BENCH_MOQ_MODULES=str(override))
        self.assertEqual((self.build(**settings), self.build(**settings)), (1, 0))


class Live(unittest.TestCase):
    def test_livekit_stats_barrier_precedes_disconnect(self):
        source = (ROOT / "adapters/webrtc-livekit-sfu/room.js").read_text()
        self.assertIn("observed-' + (sending ? 'sender' : 'receiver')", source)
        self.assertLess(source.index("observed-' +"), source.index("room.disconnect()"))

    def test_captures_build_nothing(self):
        names = {path.parent.name for path in ROOT.glob("adapters/*/build")
                 if not path.parent.name.startswith("voice-")}
        self.assertLessEqual({"webrtc-mediasoup-sfu", "moq-js-direct", "moq-js-relay", "moq-js-ws"}, names)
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

            def record(name, mode):
                work = root / f"{name}-{mode}"
                work.mkdir()
                with live_slot("browser"):
                    transport.capture(Cell(name, "livetok-parity", "low-bw", mode), 1, root / "source", work)

            with (built(ROOT / "adapters" / name / "run" for name in names),
                  ThreadPoolExecutor(min(len(names), pool_size("browser"), 8)) as pool):
                # The Epoch 2 WebSocket arm is a receiver-only playback row. Its
                # build is still exercised above, but it has no sender capture
                # contract for this source-oriented smoke matrix.
                capture_names = names - {"moq-js-ws"}
                cases = [(name, mode) for name in capture_names for mode in
                         (("sender", "receiver") if name == "moq-js-direct" else ("sender",))]
                captures = {case: pool.submit(record, *case) for case in cases}
            for case, result in captures.items():
                with self.subTest(adapter=case[0], mode=case[1]):
                    result.result()


if __name__ == "__main__":
    unittest.main()
