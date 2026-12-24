"""Host-wide exclusion and resource evidence for measured processes."""

import ctypes
import fcntl
import json
import mmap
import os
import platform
import re
import resource
import struct
import subprocess
import threading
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
# How closely a thread seen asleep bounds the wait that follows. Half the limit, so that one
# wait the kernel made up stays under it.
SCAN_S = MAX_WAIT_MS / 2000
# A thread that wakes for each video frame can have three made-up waits in 100 ms. So after the
# first, bound that thread's next ones more closely.
CLOSE_SCAN_S = SCAN_S / 4
CLOSE_FOR_S = 1


class ContendedHost(ValueError):
    """Other work held the CPU, so the capture says nothing about its adapter."""


@contextmanager
def exclusive():
    """Share a nonblocking lock across checkouts and retain its inode on exit."""
    fd = os.open(LOCK, os.O_RDONLY | os.O_CREAT | os.O_NOFOLLOW, 0o644)
    with os.fdopen(fd, "rb") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def cpuid(leaf):
    """Ask an x86 CPU about itself. Any process may."""
    with mmap.mmap(-1, mmap.PAGESIZE, prot=mmap.PROT_READ | mmap.PROT_WRITE | mmap.PROT_EXEC) as code:
        # mov eax, edi; push rbx; xor ecx, ecx; cpuid; store eax, ebx, ecx and edx at rsi; pop rbx; ret
        code.write(bytes.fromhex("89f8 53 31c9 0fa2 8906 895e04 894e08 89560c 5b c3"))
        registers, entry = (ctypes.c_uint32 * 4)(), ctypes.c_char.from_buffer(code)
        ctypes.CFUNCTYPE(None, ctypes.c_uint32, ctypes.c_void_p)(ctypes.addressof(entry))(leaf, ctypes.addressof(registers))
        del entry
    return tuple(registers)


def steal_clock():
    """Whether this machine sees time taken from its cores: "measured", "unknown", or "none" to take on bare metal.

    A count of 0 proves nothing. Hyper-V, and so Azure, takes cores without telling the guest.
    """
    if platform.machine() != "x86_64":
        return "unknown"  # No way to tell a guest from bare metal without root.
    if not re.search(r"^flags\s*:.* hypervisor\b", Path("/proc/cpuinfo").read_text(), re.M):
        return "none"
    kvm = struct.pack("<3I", *cpuid(0x40000000)[1:]) == b"KVMKVMKVM\0\0\0" and cpuid(0x40000001)[0] >> 5 & 1
    # The host offers the clock. A kernel with KVM guest support, which lists this clock too, reads it.
    clocks = Path("/sys/devices/system/clocksource/clocksource0/available_clocksource").read_text().split()
    return "measured" if kvm and "kvm-clock" in clocks else "unknown"


def require_steal_clock():
    """Refuse to record a run for publication on a VM that hides how long its cores were taken."""
    if steal_clock() == "unknown":
        raise RuntimeError("this machine cannot tell when its host takes a core away, so it cannot record a full run. "
                           "Use bare metal or a KVM guest with steal time, or pick one adapter or scenario")


class Files:
    """Room for three open files per thread, only while something is monitored. No adapter inherits it."""

    lock, users, before = threading.Lock(), 0, None

    @classmethod
    def raise_limit(cls):
        with cls.lock:
            if not cls.users:
                cls.before = soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
                resource.setrlimit(resource.RLIMIT_NOFILE, (max(soft, min(hard, 1 << 16)), hard))
            cls.users += 1

    @classmethod
    def restore_limit(cls):
        with cls.lock:
            cls.users -= 1
            if not cls.users:
                resource.setrlimit(resource.RLIMIT_NOFILE, cls.before)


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


class Thread:
    """One thread's scheduler readings, through files held open to keep each scan cheap."""

    def __init__(self, pid, tid):
        self.pid, self.tid = pid, tid
        self.ran = self.waited = 0
        self.read_ns = time.monotonic_ns() - round(1e9 * WINDOW_S)  # It may be as old as the last walk.
        self.asleep_ns, self.suspect_ns, self.last, self.core = None, None, b"", None
        self.waits, self.files = deque(), []
        try:
            for name in ("stat", "schedstat", "children"):
                self.files.append(os.open(f"/proc/{pid}/task/{tid}/{name}", os.O_RDONLY | os.O_CLOEXEC))
        except BaseException:
            self.close()
            raise

    def close(self):
        for file in self.files:
            os.close(file)

    def scan(self):
        """Take one reading. Return the CPU ns and the real wait ns since the last."""
        asked = time.monotonic_ns()
        stat = os.pread(self.files[0], 1024, 0)
        booked = os.pread(self.files[1], 96, 0)
        # The name may hold anything, so find the state after its last parenthesis.
        asleep = stat[stat.rindex(b")") + 2] != ord("R")
        # The core it runs or queues on, or ran on since the last reading.
        self.core = None if asleep and booked == self.last else int(stat[stat.rindex(b")"):].split()[37])
        if booked == self.last:  # Most threads sleep through most scans.
            self.read_ns = asked
            if asleep:
                self.asleep_ns = asked
            return 0, 0
        self.last = booked
        ran, waited, _ = map(int, booked.split())
        return self.update(asked, asleep, time.monotonic_ns(), ran, waited)

    def children(self):
        found = b""
        while part := os.pread(self.files[2], 1 << 16, len(found)):
            found += part
        return map(int, found.split())

    def update(self, asked, asleep, now, ran, waited):
        """Judge what the kernel booked by `now`, for a thread whose state was read after `asked`."""
        if ran < self.ran or waited < self.waited:  # Another thread took over this ID to exec.
            self.ran, self.waited, self.asleep_ns = 0, 0, None
        ran_ns, wait_ns = ran - self.ran, waited - self.waited
        # Linux 6.12 and later can start a wait while the thread still sleeps, and book all of that
        # sleep. No sleeping thread waits for a core, so only what followed the sleep can be real.
        # Core busy time would not do: Hyper-V does not tell its guests when it takes a core away.
        if self.asleep_ns is not None:
            possible_ns = now - self.asleep_ns
            # A sleep shorter than a scan leaves a wait that is possible, but fills most of the gap.
            if 2 * wait_ns > max(possible_ns, 1e9 * CLOSE_SCAN_S):
                self.suspect_ns = now
            wait_ns = min(wait_ns, possible_ns)
        if wait_ns:
            self.waits.append((self.read_ns, now, wait_ns))
        self.ran, self.waited, self.read_ns = ran, waited, asked
        if asleep:
            self.asleep_ns = asked
        return ran_ns, wait_ns


class Steal:
    """How long the host of this VM took each core away while a capture thread was on it."""

    def __init__(self):
        self.clock, self.worst = steal_clock(), dict(steal_ms=0)
        self.scans, self.threads, self.taken = 0, {}, {}
        self.before_ns, self.before = 0, {}

    @staticmethod
    def _read():
        """Return the time, and each core's stolen ms since boot in the kernel's 10 ms steps."""
        with open("/proc/stat", "rb") as file:
            rows = [line.split() for line in file.read().split(b"\nintr", 1)[0].splitlines()[1:]]
        return time.monotonic_ns(), {int(row[0][3:]): 1000 * int(row[8]) // os.sysconf("SC_CLK_TCK") for row in rows}

    def seen(self, thread):
        self.threads[thread.core] = self.scans, thread.pid, thread.tid

    def scan(self):
        """Close one scan, after its threads were read."""
        if self.clock != "measured":
            return
        now_ns, now = self._read()
        for core, ms in now.items():
            scan, pid, tid = self.threads.get(core, (-2, None, None))
            # The kernel counts stolen time only once the core is back, when the thread may already sleep.
            if ms == self.before.get(core, ms) or scan < self.scans - 1:
                continue
            taken = self.taken.setdefault(core, deque())
            taken.append((now_ns, self.before[core]))
            while taken[0][0] <= self.before_ns - 1e9 * WINDOW_S:
                taken.popleft()
            # Both readings are rounded down, so no more than the limit was hidden if this stays below it.
            if (steal_ms := ms - taken[0][1]) > self.worst["steal_ms"]:
                self.worst = dict(steal_ms=steal_ms, core=core, pid=pid, tid=tid)
        self.before_ns, self.before = now_ns, now
        self.scans += 1

    def take(self):
        """Return the worst 100 ms since the last call, or None if this machine cannot tell."""
        worst, self.worst = self.worst, dict(steal_ms=0)
        return None if self.clock == "unknown" else worst


class Waits:
    """How long each thread of a process tree was ready to run without getting a core."""

    def __init__(self, root: int, min_idle_pct: float):
        self.root, self.min_idle_pct = root, min_idle_pct
        self.cpus, self.nice = os.sched_getaffinity(0), os.getpriority(os.PRIO_PROCESS, 0)
        Path("/proc/self/schedstat").read_text()  # Fail here on a kernel without it.
        self.live, self.threads, self.watched, self.longest = [], {}, {}, {}
        self.wait_ns, self.tree_ns, self.worst = {}, 0, dict(wait_ms=0)
        self.steal = Steal()
        # Host and capture CPU over time, to look back over a wait of several seconds.
        self.history = deque([(*self._clock(), 0)], maxlen=64)

    def __enter__(self):
        Files.raise_limit()
        self.walk()
        self.scan()  # What came before the monitor is not the capture's.
        self.wait_ns, self.tree_ns, self.longest = {}, 0, {}
        for thread in self.threads.values():
            thread.waits.clear()
        return self

    def __exit__(self, *_):
        for tid in list(self.threads):
            self.forget(tid)
        Files.restore_limit()

    @staticmethod
    def _clock():
        """Return the time and the host's CPU ns, leaving out what this monitor itself used."""
        times = psutil.cpu_times()
        busy = times.user + times.nice + times.system + times.irq + times.softirq + times.steal
        return time.monotonic_ns(), 1e9 * busy - time.process_time_ns()

    def walk(self):
        """Find the live threads of the process tree."""
        self.live, pending, seen = [], [self.root], set()
        while pending:
            pid = pending.pop()
            self.live.append(pid)
            try:
                tids = os.listdir(f"/proc/{pid}/task")
            except (FileNotFoundError, ProcessLookupError):
                continue
            for tid in map(int, tids):
                try:
                    if tid not in self.threads:
                        self.threads[tid] = Thread(pid, tid)
                    pending += self.threads[tid].children()
                except (FileNotFoundError, ProcessLookupError):
                    continue
                seen.add(tid)
        # An open file never moves on to a new thread with a reused ID.
        for tid in self.threads.keys() - seen:
            self.forget(tid)

    def forget(self, tid):
        self.watched.pop(tid, None)
        self.threads.pop(tid).close()

    def scan(self, threads=None):
        """Read these threads, or all known ones, and keep the longest 100 ms of waiting of each."""
        for tid, thread in list((self.threads if threads is None else threads).items()):
            try:
                ran_ns, wait_ns = thread.scan()
            except ProcessLookupError:
                self.forget(tid)
                continue
            self.tree_ns += ran_ns
            if wait_ns:
                self.note(thread, wait_ns)
            if thread.core is not None:
                self.steal.seen(thread)
            if thread.suspect_ns is not None:
                if thread.read_ns - thread.suspect_ns < 1e9 * CLOSE_FOR_S:
                    self.watched[tid] = thread
                else:
                    thread.suspect_ns = None
                    self.watched.pop(tid, None)
        if threads is None:
            self.steal.scan()

    def sleep(self, due):
        """Sleep until the next full scan. Meanwhile, watch the threads with suspect waits."""
        while (left := due - time.monotonic()) > 0:
            time.sleep(min(left, CLOSE_SCAN_S) if self.watched else left)
            if self.watched and left > CLOSE_SCAN_S:
                self.scan(self.watched)

    def note(self, thread, wait_ns):
        """Add a wait that has just ended."""
        self.wait_ns[thread.pid] = self.wait_ns.get(thread.pid, 0) + wait_ns
        waits = thread.waits
        while waits[0][1] <= waits[-1][1] - 1e9 * WINDOW_S:
            waits.popleft()
        total = sum(ns for *_, ns in waits)
        if total > self.longest.get(thread.tid, (0,))[0]:
            before, _, first = waits[0]
            # The first wait ended after the reading before it, and began at most that long earlier.
            self.longest[thread.tid] = total, before - first, thread.pid

    def judge(self):
        """Keep the longest wait that the capture did not cause itself."""
        now = (*self._clock(), self.tree_ns)
        cores = os.cpu_count()
        for tid, (wait_ns, began, pid) in sorted(self.longest.items(), key=lambda item: -item[1][0]):
            if wait_ns <= 1e6 * self.worst["wait_ms"]:
                break
            start = next((past for past in reversed(self.history) if past[0] <= began), self.history[0])
            elapsed_ns, busy_ns, tree_ns = (after - before for after, before in zip(now, start))
            if (outside(wait_ns, tree_ns, busy_ns, elapsed_ns, cores, len(self.cpus) < cores, self.min_idle_pct)
                    and not own_choice(pid, tid, self.cpus, self.nice)):
                self.worst = dict(wait_ms=wait_ns / 1e6, pid=pid, tid=tid, span_ms=elapsed_ns / 1e6,
                                  tree_cpu_ms=tree_ns / 1e6, host_cpu_ms=busy_ns / 1e6)
                break
        self.longest = {}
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
                steal=waits.steal.clock, steal_s=None if waits.steal.clock == "unknown" else times.steal, max_steal=waits.steal.take(),
                used_bytes=psutil.virtual_memory().used, max_wait=waits.take(), processes=processes)


def monitor(capture: subprocess.Popen, path: Path, min_idle_pct: float, sample=sample):
    """Log the capture's process tree once a second through exit. Void it if the host starved it."""
    previous = None
    saturated = False
    due = time.monotonic()
    with Waits(capture.pid, min_idle_pct) as waits, path.open("x") as log:
        while True:
            current = sample(waits)
            print(json.dumps(current), file=log, flush=True)
            worst = current["max_wait"]
            if worst["wait_ms"] > MAX_WAIT_MS:
                raise ContendedHost(f"contended host: a thread waited {worst['wait_ms']:.1f} ms for a core: {worst}")
            taken = current["max_steal"]
            # A reading at the limit can hide up to 10 ms more.
            if taken and taken["steal_ms"] >= MAX_WAIT_MS:
                raise ContendedHost(f"contended host: a core was taken for about {taken['steal_ms']} ms from a thread on it: {taken}")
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
            # A wide gap between scans loosens the bound on a wait, so other work must not add to it.
            judged = time.monotonic()
            end = judged + 1
            while capture.returncode is None and due < end:
                due = max(due + SCAN_S, time.monotonic())
                waits.sleep(due)
                capture.poll()
                waits.scan()
                if due >= judged + WINDOW_S or due >= end or capture.returncode is not None:
                    judged = due
                    waits.judge()
                    waits.walk()
            waits.scan()  # The next sample takes a while.
