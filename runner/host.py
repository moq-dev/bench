"""Host-wide exclusion and resource evidence for measured processes."""

import fcntl
import json
import os
import subprocess
import time
from contextlib import contextmanager
from pathlib import Path

import psutil

from .matrix import POLICY

LOCK = Path("/tmp/moq-bench.lock")


@contextmanager
def exclusive():
    """Share a nonblocking lock across checkouts and retain its inode on exit."""
    fd = os.open(LOCK, os.O_RDONLY | os.O_CREAT | os.O_NOFOLLOW, 0o644)
    with os.fdopen(fd, "rb") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def sample():
    """Use cumulative CPU seconds so the last short interval is measurable."""
    times = psutil.cpu_times()
    processes = []
    runner = psutil.Process()
    for proc in [runner, *runner.children(recursive=True)]:
        try:
            with proc.oneshot():
                cpu = proc.cpu_times()
                processes.append(dict(pid=proc.pid, name=proc.name(), cpu_s=cpu.user + cpu.system,
                                      rss_bytes=proc.memory_info().rss))
        except psutil.NoSuchProcess:
            continue
    # Guest time is already included in Linux user/nice time.
    total = sum(times) - getattr(times, "guest", 0) - getattr(times, "guest_nice", 0)
    return dict(time_ns=time.monotonic_ns(), cpu_s=total - times.idle, idle_s=times.idle,
                used_bytes=psutil.virtual_memory().used, processes=processes)


def monitor(capture: subprocess.Popen, path: Path):
    """Sample the entire child tree through exit and void saturated intervals."""
    previous = None
    saturated = False
    with path.open("x") as log:
        while True:
            current = sample()
            print(json.dumps(current), file=log)
            if previous:
                elapsed = (current["time_ns"] - previous["time_ns"]) / 1e9
                if elapsed >= 1:
                    idle = current["idle_s"] - previous["idle_s"]
                    busy = current["cpu_s"] - previous["cpu_s"]
                    low = 100 * idle < POLICY["min_idle_pct"] * (idle + busy)
                    if low and saturated:
                        raise ValueError("contended host: sustained CPU saturation")
                    saturated = low
            if capture.returncode is not None:
                if capture.returncode:
                    raise subprocess.CalledProcessError(capture.returncode, capture.args)
                return
            previous = current
            try:
                capture.wait(timeout=1)
            except subprocess.TimeoutExpired:
                pass
