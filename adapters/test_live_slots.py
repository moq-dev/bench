"""Real cross-process locks with private browser and native pools."""

import fcntl
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from adapters import live_slots


class Slots(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.browser = self.root / "moq-bench-live-slots-browser"
        self.native = self.root / "moq-bench-live-slots-native"
        self.enterContext(patch.object(live_slots, "ROOT", self.root))
        self.enterContext(patch.dict(os.environ))
        os.environ.pop("BENCH_LIVE_SLOTS_BROWSER", None)
        os.environ.pop("BENCH_LIVE_SLOTS_NATIVE", None)

    def test_host_budget(self):
        for cores, gib, expected in ((None, 1, (1, 1)), (4, 8, (1, 1)), (8, 16, (2, 2)),
                                     (16, 32, (4, 4)), (64, 12, (2, 6)), (128, 502, (16, 32))):
            affinity = {0} if cores is None else set(range(cores))
            with (self.subTest(cores=cores, gib=gib), patch.object(os, "sched_getaffinity", return_value=affinity),
                  patch.object(live_slots.psutil, "virtual_memory", return_value=SimpleNamespace(total=gib << 30))):
                self.assertEqual((live_slots.pool_size(), live_slots.pool_size("native")), expected)

    def test_overrides(self):
        os.environ.update(BENCH_LIVE_SLOTS_BROWSER="3", BENCH_LIVE_SLOTS_NATIVE="7")
        self.assertEqual(live_slots.pool_size("browser"), 3)
        self.assertEqual(live_slots.pool_size("native"), 7)
        for pool in ("browser", "native"):
            name = f"BENCH_LIVE_SLOTS_{pool.upper()}"
            for value in ("", "0", "-1", "1.5", "nope", "１２"):
                with self.subTest(pool=pool, value=value), patch.dict(os.environ, {name: value}):
                    with self.assertRaisesRegex(ValueError, name):
                        live_slots.pool_size(pool)
        with self.assertRaises(ValueError):
            live_slots.pool_size("other")

    def assert_locked(self, path):
        with path.open() as probe, self.assertRaises(BlockingIOError):
            fcntl.flock(probe, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def test_independent_pools(self):
        os.environ.update(BENCH_LIVE_SLOTS_BROWSER="1", BENCH_LIVE_SLOTS_NATIVE="1")
        with patch.object(live_slots.time, "sleep", side_effect=AssertionError("pool busy")):
            with live_slots.live_slot(), live_slots.live_slot("native"):
                self.assert_locked(self.browser / "0")
                self.assert_locked(self.native / "0")
        self.assertFalse((self.root / "moq-bench-live-slots").exists())

    def test_shared_across_shells(self):
        # The child holds slot zero until its stdin closes. The parent uses a
        # larger override in the same pool without disturbing the child's lock.
        script = """
import sys
from pathlib import Path
from adapters import live_slots
live_slots.ROOT = Path(sys.argv[1])
with live_slots.live_slot():
    print("ready", flush=True)
    sys.stdin.read()
"""
        os.environ["BENCH_LIVE_SLOTS_BROWSER"] = "4"
        with subprocess.Popen([sys.executable, "-c", script, self.root], stdin=subprocess.PIPE,
                              stdout=subprocess.PIPE, umask=0o077, env={**os.environ, "BENCH_LIVE_SLOTS_BROWSER": "1"}) as child:
            self.assertEqual(child.stdout.readline(), b"ready\n")
            self.assertEqual(stat.S_IMODE(self.browser.stat().st_mode), 0o755)
            slots = [self.browser / str(i) for i in range(4)]
            for path in slots:
                self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o644)
            with ExitStack() as stack:
                for _ in range(3):
                    stack.enter_context(live_slots.live_slot())
                for path in slots:
                    self.assert_locked(path)
        self.assertEqual(child.returncode, 0)
        for path in slots:
            with path.open() as probe:
                fcntl.flock(probe, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def test_growing_an_existing_pool_preserves_locks(self):
        self.browser.mkdir()
        os.environ["BENCH_LIVE_SLOTS_BROWSER"] = "3"
        with (self.browser / "0").open("w") as held:
            fcntl.flock(held, fcntl.LOCK_EX)
            with live_slots.live_slot(), live_slots.live_slot():
                for slot in range(3):
                    self.assert_locked(self.browser / str(slot))

    def test_refuses_symlinks(self):
        for pool, root in (("browser", self.browser), ("native", self.native)):
            with self.subTest(pool=pool):
                root.symlink_to(self.root)
                with self.assertRaises(OSError), live_slots.live_slot(pool):
                    self.fail("followed directory symlink")
                root.unlink()
                root.mkdir()
                (root / "0").symlink_to(__file__)
                with self.assertRaises(OSError), live_slots.live_slot(pool):
                    self.fail("followed slot symlink")

    def test_waiter_takes_second_slot_when_first_stays_busy(self):
        os.environ["BENCH_LIVE_SLOTS_BROWSER"] = "2"
        self.browser.mkdir()
        with (self.browser / "0").open("w") as first, (self.browser / "1").open("w") as second:
            fcntl.flock(first, fcntl.LOCK_EX)
            fcntl.flock(second, fcntl.LOCK_EX)
            flock = fcntl.flock

            def nonblocking(file, flags):
                self.assertTrue(flags & fcntl.LOCK_NB)
                flock(file, flags)

            def release_second(delay):
                self.assertFalse(second.closed, "missed the free slot on the next sweep")
                second.close()

            with (patch.object(live_slots, "_turn", iter([0])), patch.object(fcntl, "flock", nonblocking),
                  patch.object(live_slots.time, "sleep", side_effect=release_second) as wait, live_slots.live_slot()):
                wait.assert_called_once()
                self.assert_locked(self.browser / "1")
