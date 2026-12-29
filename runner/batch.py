"""Capture a few runs in a row, then grade them all at once while nothing is captured."""

import os
import shutil
import signal
import subprocess
import tempfile
import time
from contextlib import contextmanager
from datetime import UTC, datetime
from itertools import groupby
from pathlib import Path

import psutil

from . import host

# Round up the measured 2.9 GB raw 70 s capture for audio scratch and the MP4.
# VMAF reads both streams through pipes. Voice needs ~3 MB per call plus up to
# 3.5 MB of replays and timelines in voice-verify, and scratch for ViSQOL.
DISK_BYTES, VOICE_DISK_BYTES = 4 * 10**9, 10 * 10**6
MEMORY_BYTES = 2 * 10**9  # A Voice worker peaks at 1.6 GB.
VOICE_BATCH = 64
MAX_CONTENTION_RETRIES = 2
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


def measure(stage: Path, jobs, clean, record, grader, options, accept, *, voice=False, diagnostic=None,
            per_capture=lambda cell, work: (), contention_reruns=None, settle=None):
    """Return what `accept` made of each (cell, seed). All Clean ones pass before any other starts."""
    contention_reruns = [] if contention_reruns is None else contention_reruns
    contention_count = 0
    physical_cores = available_cores()

    def impaired(job):
        return not clean(job[0])

    completed = {}
    for _, group in groupby(sorted(jobs, key=impaired), key=impaired):
        pending = list(group)
        while pending:
            count, workers = size(stage, voice)
            if diagnostic:  # Save a verified seed before the next capture can fail.
                count = workers = 1
            batch, pending = pending[:count], pending[count:]
            retry = []
            with workspace(stage, diagnostic) as tmp:
                captures = []
                measured = []
                for number, (cell, seed) in enumerate(batch):
                    work = tmp / ("work" if diagnostic else str(number))
                    work.mkdir()
                    # No capture competes with writes that the stamper, a grader or another capture left behind.
                    subprocess.run(["sync", "-f", stage], check=True)
                    try:
                        source = record(cell, seed, work)
                    except host.ContendedHost as error:
                        if diagnostic or contention_count >= MAX_CONTENTION_RETRIES:
                            raise
                        contention_count += 1
                        contention_reruns.append({
                            "cell": str(cell.path),
                            "seed": seed,
                            "attempt": contention_count,
                            "reason": str(error),
                            "timestamp_utc": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
                        })
                        shutil.rmtree(work)
                        if settle is not None:
                            settle()
                        retry.append((cell, seed))
                        continue
                    destination = tmp / "graded" if diagnostic else stage / "bundle" / cell.path / str(seed)
                    captures.append((source, work, destination, *per_capture(cell, work)))
                    measured.append((cell, seed))
                if captures:
                    if voice:
                        grade(grader, captures, *options, voice_workers=workers)
                    else:
                        threads = max(1, physical_cores // workers)
                        grade(grader, captures, *options, "--threads", str(threads))
                    for (cell, seed), (_, work, destination, *_) in zip(measured, captures):
                        hashes = completed[cell, seed] = accept(cell, seed, work, destination)
                        if diagnostic:
                            diagnostic.save(destination, cell, seed, hashes)
            # Let the rest of this phase run before replaying voided captures. This avoids
            # spending the whole bounded retry budget inside one short host disturbance.
            pending.extend(retry)
    return completed


def available_cores():
    """Bound the physical-core budget by the CPUs this process may use."""
    return min(psutil.cpu_count(logical=False) or 1, len(os.sched_getaffinity(0)))


def size(stage: Path, voice: bool):
    """Disk bounds queued captures. Only simultaneous workers need cores and memory."""
    disk, memory = shutil.disk_usage(stage).free, psutil.virtual_memory().available
    per_capture = VOICE_DISK_BYTES if voice else DISK_BYTES
    workers = min(memory // MEMORY_BYTES, available_cores())
    count = min(disk // per_capture, VOICE_BATCH if voice else workers)
    if not count or not workers:
        raise ValueError(f"no room to grade a capture: {disk} bytes of disk and {memory} of memory are free, "
                         f"but it takes {per_capture} and {MEMORY_BYTES}")
    return count, min(count, workers)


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


def grade(grader, captures, *options, voice_workers=None):
    """Run isolated graders. The first failure stops them all."""
    if voice_workers is not None:
        from grader.voice.score import manifests

        directory = captures[0][1].parent
        captures = [("--batch", path) for path in manifests(directory, captures, voice_workers)]
    alone = ("setpriv", "--pdeathsig", "KILL", "sh", "-c", ORPHAN_GUARD, str(os.getpid()), *ALONE)
    running = []
    try:
        with hold_interrupts():
            for capture in captures:
                if len(capture) >= 3:
                    args = [*capture[:3], *options, *capture[3:]]
                else:
                    args = [*capture, *options]
                running.append(subprocess.Popen([*alone, grader, *args], stdin=subprocess.DEVNULL,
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
