"""Host-wide exclusion and resource evidence for measured processes."""

import fcntl
import json
import os
import shutil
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
# A capture gets this many recordings. The first retry waits this long, and each later one twice as
# long, 15 minutes in all. A build can starve threads while the idle rule passes, so only time sits it out.
MAX_ATTEMPTS = 5
BACKOFF_S = 60
# Twice that, for a host that stays saturated.
MAX_WAIT_S = 30 * 60
# Everything one run may lose to contention. With 8.3 h of A/V media, or about 30 h of Voice, and
# grading, the worst case still fits the 5 days GitHub allows a self-hosted job.
MAX_LOST_S = 24 * 3600


class ContendedHost(ValueError):
    """Other work held the CPU, so the capture says nothing about its adapter."""

    def __init__(self, reason, samples=()):
        super().__init__(reason)
        self.samples = list(samples)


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


def host_cpu():
    """Use cumulative CPU seconds so the last short interval is measurable."""
    times = psutil.cpu_times()
    # Guest time is already included in Linux user/nice time.
    total = sum(times) - getattr(times, "guest", 0) - getattr(times, "guest_nice", 0)
    return dict(cpu_s=total - times.idle, idle_s=times.idle)


def saturated(before, after, min_idle_pct):
    """Whether the host ran short of idle CPU between two readings."""
    idle, busy = (after[key] - before[key] for key in ("idle_s", "cpu_s"))
    return 100 * idle < min_idle_pct * (idle + busy)


def sample(waits: Waits):
    """Read the host and every process in the capture."""
    cpu_times = host_cpu()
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
    return dict(time_ns=time.monotonic_ns(), **cpu_times,
                used_bytes=psutil.virtual_memory().used, max_wait=waits.take(), processes=processes)


def monitor(capture: subprocess.Popen, path: Path, min_idle_pct: float, sample=sample):
    """Log the capture's process tree once a second through exit. Void it if the host starved it."""
    waits = Waits(capture.pid, min_idle_pct)
    recent = deque(maxlen=3)
    low = False
    with path.open("x") as log:
        while True:
            current = sample(waits)
            print(json.dumps(current), file=log, flush=True)
            # An adapter that failed has failed, whatever else the host was doing.
            if capture.returncode:
                raise subprocess.CalledProcessError(capture.returncode, capture.args)
            previous = recent[-1] if recent else None
            recent.append(current)
            worst = current["max_wait"]
            if worst["wait_ms"] > MAX_WAIT_MS:
                raise ContendedHost(f"contended host: a thread waited {worst['wait_ms']:.1f} ms for a core", [current])
            if previous:
                elapsed = current["time_ns"] - previous["time_ns"]
                if elapsed <= 0:
                    raise ValueError("host monitor clock regressed")
                if elapsed >= 1e9:
                    was_low, low = low, saturated(previous, current, min_idle_pct)
                    if low and was_low:
                        raise ContendedHost("contended host: sustained CPU saturation", recent)
            if capture.returncode is not None:
                return
            for _ in range(round(1 / WINDOW_S)):
                try:
                    capture.wait(timeout=WINDOW_S)
                except subprocess.TimeoutExpired:
                    pass
                waits.scan()
                if capture.returncode is not None:
                    break


class Recorder:
    """Record a capture again when the host spoiled it. Nothing here sees media or a score."""

    def __init__(self, min_idle_pct: float):
        self.min_idle_pct, self.lost_s = min_idle_pct, 0

    def record(self, folder: Path, source: Path, capture):
        """Return the first uncontended recording's own folder, its result, and every attempt's record."""
        def reference():
            return {file: file.stat().st_ctime_ns for file in source.rglob("*")}

        stamped = reference()
        voids = []
        while True:
            work = folder / str(len(voids) + 1)
            work.mkdir(parents=True)
            started = time.monotonic()
            try:
                result = capture(work)
            except ContendedHost as void:
                voids.append(dict(attempt=len(voids) + 1, reason=str(void), after_s=time.monotonic() - started,
                                  samples=void.samples))
                print(f"void {work}: {void}", flush=True)
                if len(voids) == MAX_ATTEMPTS:
                    raise ContendedHost(f"contended host on all {MAX_ATTEMPTS} attempts", void.samples) from void
            else:
                if reference() != stamped:
                    raise ValueError("adapter changed the stamped reference")
                return work, result, dict(attempts=len(voids) + 1, voids=voids)
            waited_s = sum(void.get("waited_s", 0) for void in voids)
            limit_s = min(MAX_WAIT_S - waited_s, MAX_LOST_S - self.lost_s - voids[-1]["after_s"])
            voids[-1]["waited_s"] = self.settle(BACKOFF_S * 2 ** (len(voids) - 1), limit_s)
            self.lost_s += time.monotonic() - started
            # By now the voided processes are gone, so nothing they did can reach the next attempt.
            shutil.rmtree(work)
            if reference() != stamped:
                raise ValueError("adapter changed the stamped reference")

    def settle(self, floor_s, limit_s):
        """Wait out the backoff, and until the monitor's idle rule holds for two seconds."""
        started, before, quiet = time.monotonic(), host_cpu(), 0
        while (waited_s := time.monotonic() - started) < floor_s or quiet < 2:
            if waited_s >= limit_s:
                raise ContendedHost(f"contended host: no quiet spell within {limit_s:.0f} s")
            time.sleep(1)
            after = host_cpu()
            quiet = 0 if saturated(before, after, self.min_idle_pct) else quiet + 1
            before = after
        return waited_s
