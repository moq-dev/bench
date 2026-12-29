"""Host-wide exclusion and resource evidence for measured processes."""

import fcntl
import json
import math
import os
import resource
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
QUIET_SAMPLES = 3
QUIET_INTERVAL_S = 1
TICK_NS = 10**9 // os.sysconf("SC_CLK_TCK")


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


def after_name(stat):
    """The fields of a stat line from the state on."""
    return stat[stat.rindex(b")") + 2:].split()


def reaped_ns(fields):
    """CPU of all the descendants that a process has waited for, down to a clock tick."""
    return sum(map(int, fields[13:15])) * TICK_NS


def cpu_ns(pid):
    """Exact CPU of a whole process, whoever owns it."""
    return time.clock_gettime_ns(~pid << 3 | 2)  # As clock_getcpuclockid(3) does.


class Outside:
    """CPU used by every process but the capture's and this one, each read from its own clock.

    The host's busy time less the capture's would not do. It comes in clock ticks, and holds steal, which a
    hypervisor can make up by booking an idle core's sleep as a wait. Neither is another process at work.
    """

    def __init__(self):
        Path("/proc/1/stat").read_text()  # Fail here if this user cannot see the processes of others.
        self.clocks, self.reaped, self.lost_ns, self.ran_ns = {}, {}, 0, 0
        self.readings = deque(maxlen=1024)  # To look back over a wait of several seconds.

    def read(self, tree):
        """Add up what ran since the last reading. `tree` holds the capture's known processes."""
        tree, me, before, clocks, parents, reaped = set(tree), os.getpid(), self.clocks, {}, {}, {}
        for pid in map(int, filter(str.isdigit, os.listdir("/proc"))):
            if pid in tree or pid == me:
                continue
            try:
                clocks[pid] = now_ns = cpu_ns(pid)
                if now_ns != before.get(pid):  # Starting or reaping a child takes CPU.
                    with open(f"/proc/{pid}/stat", "rb") as file:
                        fields = after_name(file.read())
                    parents[pid], reaped[pid] = int(fields[1]), reaped_ns(fields)
            except (OSError, ValueError):
                clocks.pop(pid, None)  # It has exited, which its parent will show.
        for pid in list(parents):
            parent = pid
            while parent in parents:
                parent = parents[parent]
            if parent in tree:  # The capture started it after the last walk.
                del clocks[pid], reaped[pid]
        ran_ns = found_ns = 0
        for pid, total_ns in reaped.items():
            last_ns = before.get(pid, 0)
            if pid not in before or clocks[pid] < last_ns:  # It is new, even if it took over an ID.
                ran_ns += clocks[pid]
                found_ns += total_ns
            else:
                ran_ns += clocks[pid] - last_ns
                found_ns += total_ns - self.reaped[pid]
        # A parent counts its child's whole life, so leave out what the child's own clock had shown.
        for pid, last_ns in before.items():
            if clocks.get(pid, -1) < last_ns:
                found_ns -= last_ns + self.reaped.pop(pid)
        # Its parent may only have waited for it after being read, so carry a shortfall over once.
        missed_ns, self.lost_ns = found_ns + self.lost_ns, min(found_ns, 0)
        if self.readings:  # The first reading is only what came before.
            self.ran_ns += ran_ns + max(missed_ns, 0)
        self.clocks = clocks
        self.reaped.update(reaped)
        self.readings.append((time.monotonic_ns(), self.ran_ns))

    def since(self, began):
        """CPU ns from the last reading that was complete by `began`, up to the latest."""
        return self.ran_ns - next((ran for at, ran in reversed(self.readings) if at <= began), self.readings[0][1])


class Thread:
    """One thread's scheduler readings, through files held open to keep each scan cheap."""

    def __init__(self, pid, tid, absent_ns=None):
        """`absent_ns` is when the thread was last known not to exist yet, unless it is older than the monitor."""
        self.pid, self.tid = pid, tid
        self.ran = self.waited = 0
        self.read_ns = time.monotonic_ns() if absent_ns is None else absent_ns
        # A thread that does not exist waits for no core, just like one that sleeps.
        self.asleep_ns, self.suspect_ns, self.last, self.stat = absent_ns, None, b"", b""
        # Waits since the last full scan, then what other work explains of the earlier ones.
        self.fresh, self.waits, self.files = [], deque(), []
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
        """Take one reading. Return the real wait ns since the last."""
        asked = time.monotonic_ns()
        self.stat = stat = os.pread(self.files[0], 1024, 0)
        booked = os.pread(self.files[1], 96, 0)
        # The name may hold anything, so find the state after its last parenthesis.
        asleep = stat[stat.rindex(b")") + 2] != ord("R")
        if booked == self.last:  # Most threads sleep through most scans.
            self.read_ns = asked
            if asleep:
                self.asleep_ns = asked
            return 0
        self.last = booked
        ran, waited, _ = map(int, booked.split())
        return self.update(asked, asleep, time.monotonic_ns(), ran, waited)

    def name(self):
        return self.stat[self.stat.index(b"(") + 1:self.stat.rindex(b")")].decode(errors="replace")

    def children(self):
        found = b""
        while part := os.pread(self.files[2], 1 << 16, len(found)):
            found += part
        return map(int, found.split())

    def update(self, asked, asleep, now, ran, waited):
        """Judge what the kernel booked by `now`, for a thread whose state was read after `asked`."""
        if ran < self.ran or waited < self.waited:  # Another thread took over this ID to exec.
            self.ran, self.waited, self.asleep_ns = 0, 0, None
        wait_ns = waited - self.waited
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
            # The kernel books a wait once it is over. So it ended after the last reading, but may have begun
            # before, though not before the thread was last seen asleep.
            self.fresh.append((max(self.read_ns - wait_ns, self.asleep_ns or 0), now, wait_ns))
        self.ran, self.waited, self.read_ns = ran, waited, asked
        if asleep:
            self.asleep_ns = asked
        return wait_ns


class Waits:
    """How long other work kept each thread of a process tree off a core while it was ready to run."""

    def __init__(self, root: int, min_idle_pct: float):
        self.root, self.min_idle_pct = root, min_idle_pct
        self.cpus, self.nice = os.sched_getaffinity(0), os.getpriority(os.PRIO_PROCESS, 0)
        Path("/proc/self/schedstat").read_text()  # Fail here on a kernel without it.
        self.live, self.threads, self.watched, self.longest = [root], {}, {}, {}
        # Without all the cores, any wait can be the host's fault, whatever else ran.
        self.outside, self.waited = Outside() if len(self.cpus) >= os.cpu_count() else None, set()
        self.walked_ns, self.wait_ns, self.worst = None, {}, dict(wait_ms=0)
        # The capture's CPU: what its processes' clocks showed, and what only their parents saw.
        self.clocks, self.ran_ns, self.gone_ns, self.missed_ns, self.tree_ns = {}, 0, 0, 0, 0
        # Host and capture CPU over time, to look back over a wait of several seconds.
        self.history = deque(maxlen=64)

    def __enter__(self):
        Files.raise_limit()
        self.scan()  # What came before the monitor is not the capture's.
        self.wait_ns, self.longest = {}, {}
        self.history.append(self._clock())
        for thread in self.threads.values():
            thread.waits.clear()
        return self

    def __exit__(self, *_):
        for tid in list(self.threads):
            self.forget(tid)
        Files.restore_limit()

    def _clock(self):
        """Return the time, and the CPU ns of the capture, of the host, and of its hypervisor's other guests."""
        times = psutil.cpu_times()
        busy = times.user + times.nice + times.system + times.irq + times.softirq + times.steal
        return time.monotonic_ns(), self.tree_ns, 1e9 * busy, 1e9 * times.steal

    def walk(self):
        """Find the live threads of the process tree, and return the new ones."""
        began, found = time.monotonic_ns(), {}
        # The kernel can leave a child out while its siblings exit, so start from every known process.
        # A new child left out this way loses at most the part of its wait before this walk.
        self.live, pending, seen = [], [*{thread.pid for thread in self.threads.values()}, self.root], set()
        while pending:
            if (pid := pending.pop()) in seen:
                continue
            seen.add(pid)
            self.live.append(pid)
            try:
                tids = os.listdir(f"/proc/{pid}/task")
            except (FileNotFoundError, ProcessLookupError):
                continue
            for tid in map(int, tids):
                try:
                    if tid not in self.threads:
                        self.threads[tid] = found[tid] = Thread(pid, tid, self.walked_ns)
                    pending += self.threads[tid].children()
                except (FileNotFoundError, ProcessLookupError):
                    continue
        self.walked_ns = began
        return found

    def count(self):
        """Add up the capture's CPU, with that of threads and processes that came and went between scans."""
        clocks, found_ns = {}, 0
        for pid in self.live:
            try:
                clocks[pid] = cpu_ns(pid)
            except OSError:
                continue  # It has exited.
            if pid in self.threads:
                found_ns += reaped_ns(after_name(self.threads[pid].stat))
        for pid, last_ns in self.clocks.items():
            if clocks.get(pid, 0) < last_ns:  # It has exited, even if another took over its ID.
                self.gone_ns += last_ns
            else:
                self.ran_ns -= last_ns
        self.clocks = clocks
        self.ran_ns += sum(clocks.values())
        # Parents count a process once it is gone, down to a clock tick. So this can only fall short,
        # as it also does after a process that nobody waited for.
        self.missed_ns = max(self.missed_ns, found_ns - self.gone_ns)
        self.tree_ns = self.ran_ns + self.missed_ns

    def forget(self, tid):
        self.watched.pop(tid, None)
        self.threads.pop(tid).close()

    def scan(self, threads=None):
        """Read these threads, or the whole tree and what ran outside it."""
        if threads is None:
            if self.outside:
                self.outside.read(self.live)
            self.scan(self.threads)  # This forgets the dead, so the walk can tell a reused ID.
            self.scan(self.walk())
            self.count()
            self.settle()
            return
        for tid, thread in list(threads.items()):
            try:
                wait_ns = thread.scan()
            except ProcessLookupError:
                self.forget(tid)
                continue
            if wait_ns:
                self.note(thread, wait_ns)
            if thread.suspect_ns is not None:
                if thread.read_ns - thread.suspect_ns < 1e9 * CLOSE_FOR_S:
                    self.watched[tid] = thread
                else:
                    thread.suspect_ns = None
                    self.watched.pop(tid, None)

    def sleep(self, due):
        """Sleep until the next full scan. Meanwhile, watch the threads with suspect waits."""
        while (left := due - time.monotonic()) > 0:
            time.sleep(min(left, CLOSE_SCAN_S) if self.watched else left)
            if self.watched and left > CLOSE_SCAN_S:
                self.scan(self.watched)

    def note(self, thread, wait_ns):
        """Add a wait that has just ended."""
        self.wait_ns[thread.pid] = self.wait_ns.get(thread.pid, 0) + wait_ns
        self.waited.add(thread)

    def settle(self):
        """Bound the waits since the last full scan, and keep the longest 100 ms of each thread's."""
        latest = False
        for thread in self.waited:
            began, now = min(wait[0] for wait in thread.fresh), thread.fresh[-1][1]
            wait_ns = sum(ns for *_, ns in thread.fresh)
            thread.fresh = []
            if self.outside:
                # Others cannot delay a thread for longer than they ran meanwhile.
                if wait_ns > self.outside.since(began) and not latest:
                    self.outside.read(self.live)  # The last reading came before this scan.
                    latest = True
                wait_ns = min(wait_ns, self.outside.since(began))
            waits = thread.waits
            waits.append((began, now, wait_ns))
            while waits[0][1] <= now - 1e9 * WINDOW_S:
                waits.popleft()
            total = sum(ns for *_, ns in waits)
            if self.outside:  # Neighbours can share a reading, so do not count what ran then twice.
                total = min(total, self.outside.since(waits[0][0]))
            if total > self.longest.get(thread.tid, (0,))[0]:
                self.longest[thread.tid] = total, thread, tuple(waits)
        self.waited = set()

    def judge(self):
        """Keep the longest wait that the capture did not cause itself."""
        now = self._clock()
        for tid, (wait_ns, thread, waits) in sorted(self.longest.items(), key=lambda item: -item[1][0]):
            if wait_ns <= 1e6 * self.worst["wait_ms"]:
                break
            began = waits[0][0]
            start = next((past for past in reversed(self.history) if past[0] <= began), self.history[0])
            elapsed_ns, tree_ns, host_ns, steal_ns = (after - before for after, before in zip(now, start))
            if 100 * tree_ns > (100 - self.min_idle_pct) * os.cpu_count() * elapsed_ns:
                continue  # The capture filled the whole host by itself.
            if not own_choice(thread.pid, tid, self.cpus, self.nice):
                self.worst = dict(wait_ms=wait_ns / 1e6, waits_ms=[round(ns / 1e6, 3) for *_, ns in waits if ns],
                                  pid=thread.pid, tid=tid, name=thread.name(), span_ms=elapsed_ns / 1e6,
                                  outside_cpu_ms=self.outside and self.outside.since(began) / 1e6,
                                  tree_cpu_ms=tree_ns / 1e6, host_cpu_ms=host_ns / 1e6, steal_ms=steal_ns / 1e6)
                break
        self.longest = {}
        self.history.append(now)

    def take(self):
        """Return the worst window since the last call."""
        worst, self.worst = self.worst, dict(wait_ms=0)
        return worst


def capture_pid(pid):
    """The first namespace inside the host's, even for a browser that nested another."""
    with open(f"/proc/{pid}/status", "rb") as status:
        for line in status:
            if line.startswith(b"NSpid:"):
                _, host, *inner = line.split()
                return int(inner[0]) if inner else None
    raise ValueError(f"missing NSpid for process {pid}")


def sample(waits: Waits):
    """Use cumulative CPU seconds so the last short interval is measurable."""
    times = psutil.cpu_times()
    processes = []
    for pid in [os.getpid(), *waits.live]:
        try:
            proc = psutil.Process(pid)
            with proc.oneshot():
                cpu = proc.cpu_times()
                processes.append(dict(pid=pid, ppid=proc.ppid(), ns_pid=capture_pid(pid),
                                      name=proc.name(), cpu_s=cpu.user + cpu.system,
                                      wait_s=waits.wait_ns.get(pid, 0) / 1e9, rss_bytes=proc.memory_info().rss))
        except (psutil.NoSuchProcess, FileNotFoundError, ProcessLookupError):
            continue
    # Guest time is already included in Linux user/nice time.
    total = sum(times) - getattr(times, "guest", 0) - getattr(times, "guest_nice", 0)
    return dict(time_ns=time.monotonic_ns(), cpu_s=total - times.idle, idle_s=times.idle,
                steal_s=times.steal,
                used_bytes=psutil.virtual_memory().used, max_wait=waits.take(), processes=processes)


class Contention:
    """Apply the same full-capture checks to live samples and saved evidence."""

    def __init__(self, min_idle_pct):
        self.min_idle_pct = min_idle_pct
        self.previous = None
        self.saturated = False

    def check(self, current, *, live=False):
        if not isinstance(current, dict) or type(current.get("time_ns")) is not int:
            raise ValueError("invalid host.jsonl time_ns")
        worst = current.get("max_wait")
        if not isinstance(worst, dict):
            raise ValueError("invalid host.jsonl max_wait")
        for key in ("cpu_s", "idle_s", "steal_s", "used_bytes", "wait_ms"):
            value = (worst if key == "wait_ms" else current).get(key)
            if type(value) not in (int, float) or not math.isfinite(value) or value < 0:
                raise ValueError(f"invalid host.jsonl {key}")
        if worst["wait_ms"] > MAX_WAIT_MS:
            # Only the live monitor owns the thread details. Saved text must stay out of the upload log.
            details = f": {worst}" if live else ""
            raise ContendedHost(f"contended host: a thread waited {worst['wait_ms']:.1f} ms for a core{details}")
        previous = self.previous
        self.previous = current
        if previous is None:
            return
        elapsed = current["time_ns"] - previous["time_ns"]
        if elapsed <= 0:
            raise ValueError("host monitor clock regressed")
        tick_s = TICK_NS / 1e9
        if current["cpu_s"] + current["idle_s"] < previous["cpu_s"] + previous["idle_s"] - tick_s:
            raise ValueError("host.jsonl cpu_s + idle_s regressed")
        for key in ("idle_s", "steal_s"):
            if current[key] < previous[key]:
                raise ValueError(f"host.jsonl {key} regressed")
        if elapsed >= 10**9:
            idle = current["idle_s"] - previous["idle_s"]
            busy = current["cpu_s"] - previous["cpu_s"]
            low = 100 * idle < self.min_idle_pct * (idle + busy)
            if low and self.saturated:
                raise ContendedHost("contended host: sustained CPU saturation")
            self.saturated = low


def verify_log(path: Path, min_idle_pct: float):
    """Replay every sample, including warmup and shutdown."""
    contention = Contention(min_idle_pct)
    with path.open() as log:
        for line in log:
            contention.check(json.loads(line))
    if contention.previous is None:
        raise ValueError("empty host.jsonl")


def monitor(capture: subprocess.Popen, path: Path, min_idle_pct: float, sample=sample):
    """Log the capture's process tree once a second through exit. Void it if the host starved it."""
    contention = Contention(min_idle_pct)
    due = time.monotonic()
    with Waits(capture.pid, min_idle_pct) as waits, path.open("x") as log:
        while True:
            current = sample(waits)
            print(json.dumps(current), file=log, flush=True)
            capture.poll()
            if capture.returncode:
                raise subprocess.CalledProcessError(capture.returncode, capture.args)
            contention.check(current, live=True)
            if capture.returncode is not None:
                return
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
            waits.scan(waits.threads)  # The next sample takes a while, so do not add a walk to it.
