"""Host-wide exclusion and resource evidence for measured processes."""

import fcntl
import json
import os
import subprocess
import time
from collections import deque
from contextlib import contextmanager
from pathlib import Path

import psutil

LOCK = Path("/tmp/moq-bench.lock")
# One 20 ms Opus packet, the media period every row shares. A thread kept off a core for
# longer hands at least one packet on late, and the receiver keeps that delay for good.
MAX_WAIT_MS = 20
# Short enough that harmless waits do not add up to the limit.
WINDOW_S = 0.1


class ContendedHost(ValueError):
    """Other work held the CPU, so the capture says nothing about its adapter."""


@contextmanager
def exclusive():
    """Share a nonblocking lock across checkouts and retain its inode on exit."""
    fd = os.open(LOCK, os.O_RDONLY | os.O_CREAT | os.O_NOFOLLOW, 0o644)
    with os.fdopen(fd, "rb") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def own_choice(pid, tid, cpus, nice):
    """Whether a thread gave up cores or priority that the runner had left it."""
    for task in (tid, pid):
        try:
            return (not cpus <= os.sched_getaffinity(task) or os.getpriority(os.PRIO_PROCESS, task) > nice
                    or os.sched_getscheduler(task) == os.SCHED_IDLE)
        except ProcessLookupError:
            continue
    return True  # Nothing is left to blame on the host.


def outside(wait_ns, tree_ns, busy_ns, elapsed_ns, cores, restricted, min_idle_pct):
    """Whether something besides the capture explains how long one of its threads waited."""
    if 100 * tree_ns > (100 - min_idle_pct) * cores * elapsed_ns:
        return False  # The capture filled the whole host by itself.
    # Others cannot delay a thread for longer than they ran, unless they took its cores away.
    return restricted or wait_ns <= busy_ns - tree_ns


class Waits:
    """How long each thread of a process tree was ready to run without getting a core."""

    def __init__(self, root: int, min_idle_pct: float):
        self.root, self.min_idle_pct = root, min_idle_pct
        self.cpus, self.nice = os.sched_getaffinity(0), os.getpriority(os.PRIO_PROCESS, 0)
        Path("/proc/self/schedstat").read_text()  # Fail here on a kernel without it.
        self.wait_ns, self.tree_ns, self.worst = {}, 0, dict(wait_ms=0)
        self.threads = {tid: (ran, waited) for _, tid, ran, waited in self._read()}
        # Host and capture CPU at each scan, to look back over a wait of several seconds.
        self.history = deque([(*self._clock(), 0)], maxlen=64)

    @staticmethod
    def _clock():
        """Return the time and the host's CPU ns, leaving out what this monitor itself used."""
        times = psutil.cpu_times()
        busy = times.user + times.nice + times.system + times.irq + times.softirq + times.steal
        return time.monotonic_ns(), 1e9 * busy - time.process_time_ns()

    def _read(self):
        """Yield (pid, tid, CPU ns, wait ns) from the kernel for every live thread."""
        self.live, pending = [], [self.root]
        while pending:
            pid = pending.pop()
            self.live.append(pid)
            try:
                tasks = os.listdir(f"/proc/{pid}/task")
            except FileNotFoundError:
                continue
            for tid in tasks:
                try:
                    with open(f"/proc/{pid}/task/{tid}/schedstat") as file:
                        ran, waited, _ = map(int, file.read().split())
                    with open(f"/proc/{pid}/task/{tid}/children") as file:
                        pending += map(int, file.read().split())
                except (FileNotFoundError, ProcessLookupError):
                    continue
                yield pid, int(tid), ran, waited

    def scan(self):
        """Close one window. The kernel books a wait once it ends, so none is split."""
        waits = []
        for pid, tid, ran, waited in self._read():
            # A thread missed by one scan keeps its last reading. A reused ID starts over.
            before = self.threads.get(tid, (0, 0))
            if ran < before[0] or waited < before[1]:
                before = (0, 0)
            self.threads[tid] = (ran, waited)
            self.tree_ns += ran - before[0]
            waits.append((waited - before[1], pid, tid))
            self.wait_ns[pid] = self.wait_ns.get(pid, 0) + waited - before[1]
        opened = self.history[-1][0]
        now = (*self._clock(), self.tree_ns)
        cores = os.cpu_count()
        for wait_ns, pid, tid in sorted(waits, reverse=True):
            if wait_ns <= 1e6 * self.worst["wait_ms"]:
                break
            # A wait that ended in this window may have begun that long before it.
            start = next((past for past in reversed(self.history) if past[0] <= opened - wait_ns), self.history[0])
            elapsed_ns, busy_ns, tree_ns = (after - before for after, before in zip(now, start))
            if (outside(wait_ns, tree_ns, busy_ns, elapsed_ns, cores, len(self.cpus) < cores, self.min_idle_pct)
                    and not own_choice(pid, tid, self.cpus, self.nice)):
                self.worst = dict(wait_ms=wait_ns / 1e6, pid=pid, tid=tid, span_ms=elapsed_ns / 1e6,
                                  tree_cpu_ms=tree_ns / 1e6, host_cpu_ms=busy_ns / 1e6)
                break
        self.history.append(now)

    def take(self):
        """Return the worst window since the last call."""
        worst, self.worst = self.worst, dict(wait_ms=0)
        return worst


def sample(waits: Waits):
    """Use cumulative CPU seconds so the last short interval is measurable."""
    times = psutil.cpu_times()
    processes = []
    for pid in [os.getpid(), *waits.live]:
        try:
            proc = psutil.Process(pid)
            with proc.oneshot():
                cpu = proc.cpu_times()
                processes.append(dict(pid=pid, name=proc.name(), cpu_s=cpu.user + cpu.system,
                                      wait_s=waits.wait_ns.get(pid, 0) / 1e9, rss_bytes=proc.memory_info().rss))
        except psutil.NoSuchProcess:
            continue
    # Guest time is already included in Linux user/nice time.
    total = sum(times) - getattr(times, "guest", 0) - getattr(times, "guest_nice", 0)
    return dict(time_ns=time.monotonic_ns(), cpu_s=total - times.idle, idle_s=times.idle,
                used_bytes=psutil.virtual_memory().used, max_wait=waits.take(), processes=processes)


def monitor(capture: subprocess.Popen, path: Path, min_idle_pct: float, sample=sample):
    """Log the capture's process tree once a second through exit. Void it if the host starved it."""
    waits = Waits(capture.pid, min_idle_pct)
    previous = None
    saturated = False
    with path.open("x") as log:
        while True:
            current = sample(waits)
            print(json.dumps(current), file=log, flush=True)
            worst = current["max_wait"]
            if worst["wait_ms"] > MAX_WAIT_MS:
                raise ContendedHost(f"contended host: a thread waited {worst['wait_ms']:.1f} ms for a core: {worst}")
            if previous:
                elapsed = current["time_ns"] - previous["time_ns"]
                if elapsed <= 0:
                    raise ValueError("host monitor clock regressed")
                if elapsed >= 1e9:
                    idle = current["idle_s"] - previous["idle_s"]
                    busy = current["cpu_s"] - previous["cpu_s"]
                    low = 100 * idle < min_idle_pct * (idle + busy)
                    if low and saturated:
                        raise ContendedHost("contended host: sustained CPU saturation")
                    saturated = low
            if capture.returncode is not None:
                if capture.returncode:
                    raise subprocess.CalledProcessError(capture.returncode, capture.args)
                return
            previous = current
            for _ in range(round(1 / WINDOW_S)):
                try:
                    capture.wait(timeout=WINDOW_S)
                except subprocess.TimeoutExpired:
                    pass
                waits.scan()
                if capture.returncode is not None:
                    break
