"""Batches of real grader processes, with scripts in place of the graders."""

import json
import os
import shutil
import signal
import subprocess
import sys
import unittest
from collections import Counter
from itertools import product
from types import SimpleNamespace
from typing import NamedTuple
from unittest.mock import Mock, patch

from . import batch
from .testing import Folder, on_linux

# Each grader leaves a child in a session of its own, and both hold `alive` open.
GRADER = """#!/bin/sh
exec 3>"$1/alive"
setsid sleep 1000 &
echo started > "$1/started"
case $3 in *bad) exit 3;; *good) exit 0;; esac
wait
"""

# Interrupts itself right after fork number `argv[3]`, then exits 0 if `grade` left no child behind.
INTERRUPTED = """
import os, signal, subprocess, sys
from runner import batch
signal.alarm(20)
forks, fork_exec = 0, subprocess._fork_exec
def interrupted(*args):
    global forks
    pid = fork_exec(*args)
    forks += 1
    if forks == int(sys.argv[3]):
        signal.raise_signal(signal.SIGINT)
    return pid
subprocess._fork_exec = interrupted
try:
    batch.grade(sys.argv[1], [(sys.argv[2], sys.argv[2], "slow")] * 2)
except KeyboardInterrupt:
    try:
        os.waitpid(-1, os.WNOHANG)
    except ChildProcessError:
        sys.exit(0)
sys.exit(1)
"""

# Arms nothing until the test says so.
SLOW_SETPRIV = """#!/bin/sh
exec 3>"$ROOT/alive"
echo setpriv > "$ROOT/started"
read _ < "$ROOT/go"
exec "$SETPRIV" "$@"
"""


class Cell(NamedTuple):
    path: str


@on_linux
class Batch(Folder):
    def setUp(self):
        super().setUp()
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

    def test_an_interrupted_launch_leaves_no_grader(self):
        for fork in (1, 2):
            with self.subTest(fork=fork):
                subprocess.run([sys.executable, "-c", INTERRUPTED, self.grader, self.root, str(fork)], check=True)
                self.assert_all_gone()

    def test_no_grader_starts_after_the_runner_died(self):
        os.mkfifo(self.root / "go")
        started, go = (os.open(self.root / name, os.O_RDWR | os.O_NONBLOCK) for name in ("started", "go"))
        self.addCleanup(os.close, started)
        self.addCleanup(os.close, go)
        path = self.root / "bin"
        path.mkdir()
        (path / "setpriv").write_text(SLOW_SETPRIV)
        (path / "setpriv").chmod(0o755)
        env = {**os.environ, "PATH": f"{path}:{os.environ['PATH']}", "ROOT": str(self.root),
               "SETPRIV": shutil.which("setpriv")}
        code = "import sys; from runner import batch; batch.grade(sys.argv[1], [(sys.argv[2], sys.argv[2], 'good')])"
        runner = subprocess.Popen([sys.executable, "-c", code, self.grader, self.root], env=env)
        os.set_blocking(started, True)
        self.assertEqual(os.read(started, 100), b"setpriv\n")
        os.set_blocking(started, False)
        runner.kill()
        runner.wait()
        os.write(go, b"\n")
        os.set_blocking(self.alive, True)
        self.assertEqual(os.read(self.alive, 1), b"")
        with self.assertRaises(BlockingIOError):
            os.read(started, 1)

    def test_clean_passes_before_anything_else_is_captured(self):
        events = []

        def record(cell, seed, work):
            self.assertTrue(work.is_dir())
            events.append(("record", cell.path, seed))
            return "source"

        def grade(grader, captures, *options):
            self.assertEqual((grader, options), ("grader", ("--option", "--threads", "1")))
            for _, work, destination, flag, value in captures:
                self.assertEqual((flag, value), ("--capture", f"{destination.parent.name}/{work.name}"))
            events.append(("grade", len(captures)))

        def accept(cell, work, destination):
            seed = int(destination.name)
            self.assertEqual(destination, self.root / "bundle" / cell.path / str(seed))
            events.append(("accept", cell.path, seed))
            return cell.path, seed

        jobs = list(product((Cell("low-bw"), Cell("clean")), (1, 2, 3)))
        with (patch.object(batch, "size", return_value=(2, 2)), patch.object(batch, "grade", grade),
              patch.object(batch.psutil, "cpu_count", return_value=2),
              patch.object(batch.subprocess, "run", lambda command, check: events.append(command[0]))):
            completed = batch.measure(self.root, jobs, lambda cell: cell.path == "clean", record, "grader",
                                      ("--option",), accept,
                                      per_capture=lambda cell, work: ("--capture", f"{cell.path}/{work.name}"))
        self.assertEqual(completed, {(cell, seed): (cell.path, seed) for cell, seed in jobs})
        expected = []
        for path in ("clean", "low-bw"):
            for seeds in ((1, 2), (3,)):
                for seed in seeds:
                    expected += ["sync", ("record", path, seed)]
                expected += [("grade", len(seeds))] + [("accept", path, seed) for seed in seeds]
        self.assertEqual(events, expected)

    def test_av_grader_shares_physical_cores_across_workers(self):
        for diagnostic, cores, workers, threads in ((True, 8, 3, 8), (False, 8, 3, 2), (False, 2, 3, 1)):
            with (self.subTest(diagnostic=diagnostic, cores=cores, workers=workers),
                  patch.object(batch.psutil, "cpu_count", return_value=cores),
                  patch.object(batch.os, "sched_getaffinity", return_value=set(range(cores))),
                  patch.object(batch, "size", return_value=(workers, workers)),
                  patch.object(batch, "grade") as grade, patch.object(batch.subprocess, "run")):
                batch.measure(self.root, [(Cell("clean"), 1)], lambda _: True, Mock(return_value=self.root),
                              self.grader, (), Mock(), diagnostic=Mock() if diagnostic else None)
                self.assertEqual(grade.call_args.args[-2:], ("--threads", str(threads)))

    def test_contention_reruns_are_logged_and_bounded_across_the_run(self):
        jobs = [(Cell("clean"), 1)]
        attempts = 0
        reruns = []

        def record(cell, seed, work):
            nonlocal attempts
            attempts += 1
            if attempts <= 2:
                (work / "voided").write_text("discard me")
                raise batch.host.ContendedHost(f"contention {attempts}")
            self.assertFalse((work / "voided").exists())
            return "source"

        def accept(cell, work, destination):
            return "accepted"

        with (patch.object(batch, "size", return_value=(1, 1)), patch.object(batch, "grade"),
              patch.object(batch.subprocess, "run")):
            settle = Mock()
            completed = batch.measure(self.root, jobs, lambda cell: True, record, "grader", (), accept,
                                      contention_reruns=reruns, settle=settle)
        self.assertEqual(completed, {(Cell("clean"), 1): "accepted"})
        self.assertEqual(attempts, 3)
        self.assertEqual([entry["attempt"] for entry in reruns], [1, 2])
        self.assertEqual([entry["cell"] for entry in reruns], ["clean", "clean"])
        self.assertEqual([entry["seed"] for entry in reruns], [1, 1])
        self.assertEqual([entry["reason"] for entry in reruns], ["contention 1", "contention 2"])
        self.assertEqual(settle.call_count, 2)

    def test_contention_retry_waits_for_the_remaining_phase(self):
        jobs = [(Cell("first"), 1), (Cell("second"), 1)]
        seen, reruns = [], []

        def record(cell, seed, work):
            seen.append(cell.path)
            if cell.path == "first" and seen.count("first") == 1:
                raise batch.host.ContendedHost("brief contention")
            return "source"

        def accept(cell, work, destination):
            return "accepted"

        with (patch.object(batch, "size", return_value=(1, 1)), patch.object(batch, "grade"),
              patch.object(batch.subprocess, "run")):
            batch.measure(self.root, jobs, lambda cell: True, record, "grader", (), accept,
                          contention_reruns=reruns)
        self.assertEqual(seen, ["first", "second", "first"])
        self.assertEqual([entry["cell"] for entry in reruns], ["first"])

    def test_third_contention_void_aborts_without_a_third_rerun_record(self):
        attempts, reruns = 0, []

        def record(cell, seed, work):
            nonlocal attempts
            attempts += 1
            raise batch.host.ContendedHost("still contended")

        settle = Mock()
        with (patch.object(batch, "size", return_value=(1, 1)), patch.object(batch.subprocess, "run"),
              self.assertRaisesRegex(batch.host.ContendedHost, "still contended")):
            batch.measure(self.root, [(Cell("clean"), 1)], lambda cell: True, record, "grader", (), lambda *args: None,
                          contention_reruns=reruns, settle=settle)
        self.assertEqual((attempts, len(reruns)), (3, 2))
        self.assertEqual(settle.call_count, 2)

    def test_diagnostic_and_non_contention_failures_never_retry(self):
        for diagnostic, error in ((SimpleNamespace(output=self.root / "diagnostic", keep_failed=False), batch.host.ContendedHost("void")),
                                  (None, RuntimeError("adapter failed"))):
            attempts = 0

            def record(cell, seed, work):
                nonlocal attempts
                attempts += 1
                raise error

            settle = Mock()
            with (self.subTest(diagnostic=bool(diagnostic)), patch.object(batch, "size", return_value=(1, 1)),
                  patch.object(batch.subprocess, "run"), self.assertRaises(type(error))):
                batch.measure(self.root, [(Cell("clean"), 1)], lambda cell: True, record, "grader", (), lambda *args: None,
                              diagnostic=diagnostic, contention_reruns=[], settle=settle)
            self.assertEqual(attempts, 1)
            self.assertEqual(settle.call_count, 0)

    def test_voice_workers_share_clean_and_impaired_batches_separately(self):
        self.grader.write_text("""#!/usr/bin/env python3
import json, sys
assert sys.argv[1] == "--batch"
with open(sys.argv[2]) as manifest:
    for source, work, destination in json.load(manifest):
        with open(work + "/graded", "w") as out:
            json.dump([source, destination, sys.argv[2]], out)
""")
        accepted = []

        def record(cell, seed, work):
            if cell.path != "clean":
                self.assertEqual(accepted[:5], ["clean"] * 5)
            return self.root / "input"

        def accept(cell, work, destination):
            source, output, worker = json.loads((work / "graded").read_text())
            self.assertEqual((source, output), (str(self.root / "input"), str(destination)))
            accepted.append(cell.path)
            return worker

        jobs = list(product((Cell("impaired"), Cell("clean")), range(5)))
        with patch.object(batch, "size", return_value=(64, 2)), patch.object(batch.subprocess, "run"):
            completed = batch.measure(self.root, jobs, lambda cell: cell.path == "clean", record, self.grader,
                                      (), accept, voice=True)
        self.assertEqual(set(completed), set(jobs))
        self.assertEqual(accepted, ["clean"] * 5 + ["impaired"] * 5)
        self.assertEqual(sorted(Counter(completed.values()).values()), [2, 2, 3, 3])

    def test_a_batch_fits_the_host(self):
        def size(cores, disk, memory, voice=False):
            with (patch.object(batch.psutil, "cpu_count", return_value=cores),
                  patch.object(batch.os, "sched_getaffinity", return_value=set(range(cores))),
                  patch.object(batch.psutil, "virtual_memory", return_value=SimpleNamespace(available=memory)),
                  patch.object(batch.shutil, "disk_usage", return_value=SimpleNamespace(free=disk))):
                return batch.size(self.root, voice)

        disk, memory = batch.DISK_BYTES, batch.MEMORY_BYTES
        self.assertEqual(size(8, 100 * disk, 100 * memory), (8, 8))
        self.assertEqual(size(8, 4 * disk - 1, 100 * memory), (3, 3))
        self.assertEqual(size(8, 100 * disk, 5 * memory), (5, 5))
        self.assertEqual(size(8, disk, 5 * memory, True), (64, 5))
        self.assertEqual(size(8, 3 * batch.VOICE_DISK_BYTES, 9 * memory, True), (3, 3))
        self.assertEqual(size(2, 7 * batch.VOICE_DISK_BYTES, 9 * memory, True), (7, 2))
        for short in ((8, disk - 1, memory), (8, disk, memory - 1)):
            with self.assertRaisesRegex(ValueError, "no room"):
                size(*short)

if __name__ == "__main__":
    unittest.main()
