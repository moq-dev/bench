"""Capture a few runs in a row, then grade them all at once while nothing is captured."""

import os
import shutil
import signal
import subprocess
import tempfile
import time
from itertools import groupby, islice
from pathlib import Path

import psutil

# The most one capture needs until its scores are done, rounded up from measurements: 2.9 GB of raw
# A/V plus 3.3 GB of frames for VMAF, and 1.6 GB of memory for a Voice grader.
DISK_BYTES, MEMORY_BYTES = 7 * 10**9, 2 * 10**9
# The kernel kills all that a grader started when the runner dies, however it dies. Without a
# failure, `unshare` exits only after the last of those processes.
ALONE = ("setpriv", "--pdeathsig", "KILL", "unshare", "-Ur", "--pid", "--fork", "--kill-child", "--mount-proc")
# Then the monitor alone judges whether the host is too busy for the next capture.
SETTLE_S = 30


def measure(stage: Path, jobs, clean, record, grader, options, accept):
    """Return what `accept` made of each (cell, seed). All Clean ones pass before any other starts."""
    completed = {}
    for _, group in groupby(jobs, key=lambda job: clean(job[0])):
        while batch := list(islice(group, size(stage))):
            with tempfile.TemporaryDirectory(dir=stage) as tmp:
                captures = []
                for number, (cell, seed) in enumerate(batch):
                    work = Path(tmp, str(number))
                    work.mkdir()
                    source = record(cell, seed, work)
                    captures.append((source, work, stage / "bundle" / cell.path / str(seed)))
                busy = psutil.cpu_percent(interval=1)
                grade(grader, captures, *options)
                for (cell, seed), (_, work, destination) in zip(batch, captures):
                    completed[cell, seed] = accept(cell, work, destination)
            settle(stage, busy)
    return completed


def size(stage: Path):
    """One capture per physical core, or as many as the free disk and memory can take."""
    disk, memory = shutil.disk_usage(stage).free, psutil.virtual_memory().available
    room = min(disk // DISK_BYTES, memory // MEMORY_BYTES)
    if not room:
        raise ValueError(f"no room to grade a capture: {disk} bytes of disk and {memory} of memory are free, "
                         f"but it takes {DISK_BYTES} and {MEMORY_BYTES}")
    return min(room, psutil.cpu_count(logical=False))


def grade(grader, captures, *options):
    """Run one grader per (source, capture, destination). The first failure stops them all."""
    running = []
    try:
        for capture in captures:
            running.append(subprocess.Popen([*ALONE, grader, *capture, *options], stdin=subprocess.DEVNULL,
                                            process_group=running[0].pid if running else 0))
        waiting = set(running)
        while waiting:
            os.waitid(os.P_PGID, running[0].pid, os.WEXITED | os.WNOWAIT)
            for process in [process for process in waiting if process.poll() is not None]:
                if process.returncode:
                    raise subprocess.CalledProcessError(process.returncode, process.args)
                waiting.remove(process)
    except BaseException:
        while running:
            try:
                os.killpg(running[0].pid, signal.SIGKILL)
            except ProcessLookupError:
                break
            for process in running:
                process.poll()
            time.sleep(0.01)
        raise


def settle(stage: Path, busy: float):
    """Write back what the graders left, then wait for a second as idle as the one before them."""
    subprocess.run(["sync", "-f", stage], check=True)
    deadline = time.monotonic() + SETTLE_S
    while psutil.cpu_percent(interval=1) > busy and time.monotonic() < deadline:
        pass
