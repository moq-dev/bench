"""Capture a few runs in a row, then grade them all at once while nothing is captured."""

import os
import shutil
import signal
import subprocess
import tempfile
import time
from contextlib import contextmanager
from itertools import groupby, islice
from pathlib import Path

import psutil

# The most one capture needs until its scores are done, rounded up from measurements: 2.9 GB of raw
# A/V plus 3.3 GB of frames for VMAF, and 1.6 GB of memory for a Voice grader.
DISK_BYTES, MEMORY_BYTES = 7 * 10**9, 2 * 10**9
# The kernel kills all that a grader started when the runner dies, however it dies. Without a
# failure, `unshare` exits only after the last of those processes. The shell, given the runner's PID
# as `$0`, stops a grader whose runner died before `setpriv` could ask for that.
ORPHAN_GUARD = '[ "$PPID" = "$0" ] || exit 1; exec "$@"'
ALONE = ("unshare", "-Ur", "--pid", "--fork", "--kill-child", "--mount-proc")


@contextmanager
def workspace(stage, diagnostic):
    with tempfile.TemporaryDirectory(dir=stage) as tmp:
        try:
            yield Path(tmp)
        except BaseException as error:
            if diagnostic and diagnostic.keep_failed:
                output = diagnostic.output
                failed = output.with_name(output.name + ".failed")
                if os.path.lexists(failed):
                    failed = output.with_name(f"{output.name}.{Path(tmp).name}.failed")
                Path(tmp).rename(failed)
                error.add_note(f"Kept failed capture in {failed}")
            raise


def measure(stage: Path, jobs, clean, record, grader, options, accept, *, diagnostic=None):
    """Return what `accept` made of each (cell, seed). All Clean ones pass before any other starts."""
    def impaired(job):
        return not clean(job[0])

    completed = {}
    for _, group in groupby(sorted(jobs, key=impaired), key=impaired):
        # Close a diagnostic seed before the next capture can fail.
        while batch := list(islice(group, size(stage, diagnostic))):
            with workspace(stage, diagnostic) as tmp:
                captures = []
                for number, (cell, seed) in enumerate(batch):
                    work = tmp / ("work" if diagnostic else str(number))
                    work.mkdir()
                    # No capture competes with writes that the stamper, a grader or another capture left behind.
                    subprocess.run(["sync", "-f", stage], check=True)
                    source = record(cell, seed, work)
                    destination = tmp / "graded" if diagnostic else stage / "bundle" / cell.path / str(seed)
                    captures.append((source, work, destination))
                grade(grader, captures, *options)
                for (cell, seed), (_, work, destination) in zip(batch, captures):
                    hashes = completed[cell, seed] = accept(cell, work, destination)
                    if diagnostic:
                        diagnostic.save(destination, cell, seed, hashes)
    return completed


def size(stage: Path, diagnostic=None):
    """One capture per physical core, or as many as the free disk and memory can take."""
    disk, memory = shutil.disk_usage(stage).free, psutil.virtual_memory().available
    room = min(disk // DISK_BYTES, memory // MEMORY_BYTES)
    if not room:
        raise ValueError(f"no room to grade a capture: {disk} bytes of disk and {memory} of memory are free, "
                         f"but it takes {DISK_BYTES} and {MEMORY_BYTES}")
    return 1 if diagnostic else min(room, psutil.cpu_count(logical=False))


@contextmanager
def hold_interrupts():
    """Deliver a Ctrl-C only after the block, since one inside `Popen` can lose a process it started."""
    held = []
    previous = signal.signal(signal.SIGINT, lambda *_: held.append(True))
    try:
        yield
    finally:
        signal.signal(signal.SIGINT, previous)
        if held:
            signal.raise_signal(signal.SIGINT)


def grade(grader, captures, *options):
    """Run one grader per (source, capture, destination). The first failure stops them all."""
    alone = ("setpriv", "--pdeathsig", "KILL", "sh", "-c", ORPHAN_GUARD, str(os.getpid()), *ALONE)
    running = []
    try:
        with hold_interrupts():
            for capture in captures:
                running.append(subprocess.Popen([*alone, grader, *capture, *options], stdin=subprocess.DEVNULL,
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
            # A zombie keeps its group alive, so reap every child in it, recorded or not.
            try:
                while os.waitpid(-running[0].pid, os.WNOHANG)[0]:
                    pass
            except ChildProcessError:
                pass
            time.sleep(0.01)
        # Let each `Popen` see that its process is gone.
        for process in running:
            process.poll()
        raise
