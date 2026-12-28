"""Host-wide exclusion and resource evidence for measured processes."""

import fcntl
import json
import os
import subprocess
import time
from contextlib import contextmanager
from pathlib import Path

import psutil

LOCK = Path("/tmp/moq-bench.lock")
INTERVAL_S = 1
# What one interval may lose to a hypervisor, and to work that is not the capture's. Neither can
# hold up a thread for longer than it ran.
STEAL_LIMIT_MS = 20  # One Opus packet, the media period every row shares.
OUTSIDE_LIMIT_MS = 100
QUIET_SAMPLES = 3
QUIET_INTERVAL_S = 1


class ContendedHost(ValueError):
    """Other work held the CPU, so the capture says nothing about its adapter."""


def wait_for_quiet(min_idle_pct: float, read=None):
    """Wait until the host has met its idle policy for three consecutive samples."""
    read = psutil.cpu_percent if read is None else read
    quiet = 0
    while quiet < QUIET_SAMPLES:
        busy = read(interval=QUIET_INTERVAL_S)
        quiet = quiet + 1 if busy <= 100 - min_idle_pct else 0


@contextmanager
def exclusive():
    """Share a nonblocking lock across checkouts and retain its inode on exit."""
    try:
        fd = os.open(LOCK, os.O_RDONLY | os.O_NOFOLLOW)
    except FileNotFoundError:
        try:
            fd = os.open(LOCK, os.O_RDONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o644)
        except FileExistsError:
            fd = os.open(LOCK, os.O_RDONLY | os.O_NOFOLLOW)
        else:
            os.fchmod(fd, 0o644)
    with os.fdopen(fd, "rb") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def capture_pid(pid):
    """The first namespace inside the host's, even for a browser that nested another."""
    with open(f"/proc/{pid}/status", "rb") as status:
        for line in status:
            if line.startswith(b"NSpid:"):
                _, host, *inner = line.split()
                return int(inner[0]) if inner else None
    raise ValueError(f"missing NSpid for process {pid}")


def tree(capture: subprocess.Popen):
    """Read this process and the capture's live ones, and all CPU seconds they and their reaped children used."""
    while True:
        processes, cpu_s = [], 0
        found = [psutil.Process()]
        if capture.returncode is None:
            root = psutil.Process(capture.pid)
            found += [root, *root.children(recursive=True)]
        try:
            # Parents come first. So a child that exits now goes missing here, not from the sum.
            for proc in found:
                with proc.oneshot():
                    cpu = proc.cpu_times()
                    cpu_s += sum(cpu[:4])
                    processes.append(dict(pid=proc.pid, ppid=proc.ppid(), ns_pid=capture_pid(proc.pid), name=proc.name(),
                                          cpu_s=cpu.user + cpu.system, rss_bytes=proc.memory_info().rss))
            return processes, cpu_s
        except (psutil.NoSuchProcess, FileNotFoundError, ProcessLookupError):
            continue  # Its parent now holds its CPU time.


def sample(capture: subprocess.Popen):
    """Use cumulative CPU seconds so the last short interval is measurable."""
    now, times = time.monotonic_ns(), psutil.cpu_times()
    processes, capture_cpu_s = tree(capture)
    # Guest time is already included in Linux user/nice time.
    total = sum(times) - getattr(times, "guest", 0) - getattr(times, "guest_nice", 0)
    return dict(time_ns=now, cpu_s=total - times.idle, idle_s=times.idle, iowait_s=times.iowait, steal_s=times.steal,
                capture_cpu_s=capture_cpu_s, used_bytes=psutil.virtual_memory().used, processes=processes)


def saturated(previous, current, min_idle_pct):
    """Whether a full interval stayed below the idle policy. I/O wait and steal count as busy."""
    idle, busy = (current[key] - previous[key] for key in ("idle_s", "cpu_s"))
    return 100 * idle < min_idle_pct * (idle + busy)


def lost_ms(previous, current):
    """The CPU time that went to the hypervisor and to work outside the capture, in whole kernel ticks."""
    def outside(row):
        return row["cpu_s"] - row["iowait_s"] - row["steal_s"] - row["capture_cpu_s"]
    return round(1000 * (current["steal_s"] - previous["steal_s"])), round(1000 * (outside(current) - outside(previous)))


def monitor(capture: subprocess.Popen, path: Path, min_idle_pct: float, sample=sample):
    """Log the capture's process tree once a second through exit. Void it if the host starved it."""
    previous = None
    low = False
    with path.open("x") as log:
        while True:
            current = sample(capture)
            print(json.dumps(current), file=log, flush=True)
            capture.poll()
            if capture.returncode:
                raise subprocess.CalledProcessError(capture.returncode, capture.args)
            if previous:
                elapsed = current["time_ns"] - previous["time_ns"]
                if elapsed <= 0:
                    raise ValueError("host monitor clock regressed")
                stolen, outside = lost_ms(previous, current)
                if stolen > STEAL_LIMIT_MS:
                    raise ContendedHost(f"contended host: the hypervisor took {stolen} ms in {elapsed / 1e9:.2f} s")
                if outside > OUTSIDE_LIMIT_MS:
                    raise ContendedHost(f"contended host: other work used {outside} ms of CPU in {elapsed / 1e9:.2f} s")
                if elapsed >= 1e9 * INTERVAL_S:
                    was_low, low = low, saturated(previous, current, min_idle_pct)
                    if was_low and low:
                        raise ContendedHost("contended host: sustained CPU saturation")
            previous = current
            if capture.returncode is not None:
                return
            try:
                capture.wait(INTERVAL_S)
            except subprocess.TimeoutExpired:
                pass
