"""Batches of real grader processes, with scripts in place of the graders."""

import os
import signal
import subprocess
import sys
import tempfile
import unittest
from itertools import product
from pathlib import Path
from types import SimpleNamespace
from typing import NamedTuple
from unittest.mock import patch

from . import batch

# Each grader leaves a child in a session of its own, and both hold `alive` open.
GRADER = """#!/bin/sh
exec 3>"$1/alive"
setsid sleep 1000 &
echo started > "$1/started"
case $3 in *bad) exit 3;; *good) exit 0;; esac
wait
"""


class Cell(NamedTuple):
    path: str


@unittest.skipUnless(sys.platform == "linux", "requires Linux namespaces")
class Batch(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.grader = self.root / "grader"
        self.grader.write_text(GRADER)
        self.grader.chmod(0o755)
        for name in ("alive", "started"):
            os.mkfifo(self.root / name)
        self.alive = os.open(self.root / "alive", os.O_RDONLY | os.O_NONBLOCK)
        self.addCleanup(os.close, self.alive)

    def captures(self, *names):
        return [(self.root, self.root, name) for name in names]

    def assert_all_gone(self):
        # With a writer left, this raises BlockingIOError instead.
        self.assertEqual(os.read(self.alive, 1), b"")

    def test_nothing_outlives_a_batch(self):
        started = os.open(self.root / "started", os.O_RDWR)
        self.addCleanup(os.close, started)
        batch.grade(self.grader, self.captures("good", "good"))
        self.assert_all_gone()
        with self.assertRaisesRegex(subprocess.CalledProcessError, "status 3"):
            batch.grade(self.grader, self.captures("slow", "bad", "slow"))
        self.assert_all_gone()

    def test_graders_die_with_the_runner(self):
        code = "import sys; from runner import batch; batch.grade(sys.argv[1], [(sys.argv[2], sys.argv[2], 'slow')] * 2)"
        for sent in (signal.SIGKILL, signal.SIGTERM, signal.SIGINT):
            with self.subTest(sent=sent):
                runner = subprocess.Popen([sys.executable, "-c", code, self.grader, self.root], stderr=subprocess.DEVNULL)
                with (self.root / "started").open() as started:
                    self.assertEqual(started.readline(), "started\n")
                runner.send_signal(sent)
                self.assertEqual(runner.wait(), -sent)
                # The kernel kills them when the runner ends, not before.
                os.set_blocking(self.alive, True)
                self.assertEqual(os.read(self.alive, 1), b"")
                os.set_blocking(self.alive, False)

    def test_clean_passes_before_anything_else_is_captured(self):
        events = []

        def record(cell, seed, work):
            self.assertTrue(work.is_dir())
            events.append(("record", cell.path, seed))
            return "source"

        def grade(grader, captures, *options):
            self.assertEqual((grader, options), ("grader", ("--option",)))
            events.append(("grade", len(captures)))

        def accept(cell, work, destination):
            seed = int(destination.name)
            self.assertEqual(destination, self.root / "bundle" / cell.path / str(seed))
            events.append(("accept", cell.path, seed))
            return cell.path, seed

        jobs = list(product((Cell("clean"), Cell("low-bw")), (1, 2, 3)))
        with (patch.object(batch, "size", return_value=2), patch.object(batch, "grade", grade),
              patch.object(batch, "settle", lambda *_: events.append(("settle",)))):
            completed = batch.measure(self.root, jobs, lambda cell: cell.path == "clean", record, "grader",
                                      ("--option",), accept)
        self.assertEqual(completed, {(cell, seed): (cell.path, seed) for cell, seed in jobs})
        expected = []
        for path in ("clean", "low-bw"):
            for seeds in ((1, 2), (3,)):
                expected += [("record", path, seed) for seed in seeds] + [("grade", len(seeds))]
                expected += [("accept", path, seed) for seed in seeds] + [("settle",)]
        self.assertEqual(events, expected)

    def test_a_batch_fits_the_host(self):
        def size(cores, disk, memory):
            with (patch.object(batch.psutil, "cpu_count", return_value=cores),
                  patch.object(batch.psutil, "virtual_memory", return_value=SimpleNamespace(available=memory)),
                  patch.object(batch.shutil, "disk_usage", return_value=SimpleNamespace(free=disk))):
                return batch.size(self.root)

        disk, memory = batch.DISK_BYTES, batch.MEMORY_BYTES
        self.assertEqual(size(8, 100 * disk, 100 * memory), 8)
        self.assertEqual(size(8, 4 * disk - 1, 100 * memory), 3)
        self.assertEqual(size(8, 100 * disk, 5 * memory), 5)
        for short in ((8, disk - 1, memory), (8, disk, memory - 1)):
            with self.assertRaisesRegex(ValueError, "no room"):
                size(*short)

    def test_the_host_settles_before_the_next_capture(self):
        with patch.object(batch.psutil, "cpu_percent", side_effect=[90, 12.1, 12, 0]) as busy:
            batch.settle(self.root, 12)
        self.assertEqual(busy.call_count, 3)
        # Other work that stays is for the monitor to judge.
        with patch.object(batch.psutil, "cpu_percent", return_value=50), patch.object(batch, "SETTLE_S", 0):
            batch.settle(self.root, 12)


if __name__ == "__main__":
    unittest.main()
