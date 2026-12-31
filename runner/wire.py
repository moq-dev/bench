"""Split netns wire helpers."""

import json
import re
import select
import subprocess
import threading
import time
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from functools import wraps
from pathlib import Path

Command = Sequence[str | Path]
# MoQ audio-quality's bind allowance also bounds the final drain.
BIND_MS = 20_000
STARTUP_MS = 2 * BIND_MS

from .flows import FlowObserver
from . import netns
from .netns import Link, ROLE, WIRE_GAP_MS, check_schedule, check_support, mismatch, now, setup

def on_clock(stamp_ms, started_ms):
    """Whether a role read this stamp from `now`'s clock since the capture started."""
    return type(stamp_ms) in (int, float) and started_ms <= stamp_ms <= now()
def read_origin(control: Path, started: float):
    """Read an adapter's frame-zero announcement on the supervisor clock."""
    try:
        text = (Path(control) / "origin.json").read_text()
    except FileNotFoundError:
        return None
    origin = json.loads(text)["origin_ms"]
    if not on_clock(origin, started):
        raise ValueError(f"origin.json is not on the capture's monotonic clock: {origin}")
    return origin
def read_event_anchor(work: Path, anchor_name: str | None, started: float, offsets: dict[str, int]):
    """Read the first requested endpoint event from append-only JSONL logs."""
    event_names = {
        "utterance": {"utterance_started", "speech_started"},
        "first-audio": {"first_audio", "tts_first_audio"},
    }.get(anchor_name, {"utterance_started", "speech_started", "first_audio", "tts_first_audio"})
    roles = ("agent",) if anchor_name == "first-audio" else ("caller", "agent")
    for role in roles:
        path = Path(work) / role / f"{role}.events.jsonl"
        try:
            events = path.open("rb")
        except FileNotFoundError:
            continue
        with events:
            events.seek(offsets.get(role, 0))
            for line in events:
                # An append may still be in progress, even inside a UTF-8 character.
                if not line.endswith(b"\n"):
                    break
                offsets[role] = events.tell()
                event = json.loads(line)
                if event.get("event") not in event_names:
                    continue
                stamp = event.get("monotonic_ms", event.get("timestamp_ms"))
                if not on_clock(stamp, started):
                    raise ValueError(f"{event['event']} is not on the capture's monotonic clock")
                return stamp
    return None
def read_ready(child: subprocess.Popen, expected_ip: str, timeout_ms: float = 20_000) -> str:
    """Read and validate a newline-delimited endpoint announcement once."""
    if child.stdout is None:
        raise ValueError("ready announcement requires a piped stdout")
    deadline = now() + timeout_ms
    limit = len('{"ready": "10.231.0.2:65535"}')
    line = bytearray()
    while len(line) <= limit:
        if not select.select([child.stdout], [], [], max(0, deadline - now()) / 1000)[0]:
            raise TimeoutError("Voice agent did not bind")
        byte = child.stdout.read(1)
        if byte == b"\n":
            break
        if not byte:
            raise ValueError("agent exited before binding")
        line.extend(byte)
    else:
        raise ValueError("oversized Voice agent announcement")
    try:
        target = json.loads(line)["ready"]
    except (json.JSONDecodeError, KeyError, TypeError) as error:
        raise ValueError("invalid ready announcement") from error
    if not re.fullmatch(rf"{re.escape(expected_ip)}:[1-9][0-9]{{0,4}}", str(target)) or int(str(target).split(":")[1]) > 65535:
        raise ValueError(f"agent failed to bind: {target}")
    # Keep draining after the ready line so verbose adapters cannot block on
    # their stdout pipe while the capture is running.
    threading.Thread(target=child.stdout.read, daemon=True).start()
    return target
def qdisc_sample(reading: dict, origin: float, directions=("up", "down")) -> dict:
    """Project cumulative qdisc counters into a relative wire-series row."""
    sample = dict(time_ms=reading["time_ms"] - origin)
    for direction in directions:
        queue = reading[direction]["qdiscs"][0]
        sample[direction] = dict(bytes=queue.get("bytes", 0), backlog=queue.get("backlog", 0),
                                 drops=queue.get("drops", 0))
    return sample
def verify_wire_series(path: Path, boundaries: dict, directions=("up", "down"), gap_ms: int = WIRE_GAP_MS) -> None:
    """Verify A/V qdisc samples and exact readings at score boundaries."""
    samples = [json.loads(line) for line in Path(path).read_text().splitlines()]
    if not samples:
        raise ValueError("wire series is empty")
    previous = None
    previous_at = None
    for sample in samples:
        at = sample.get("time_ms")
        if type(at) not in (int, float) or (previous is not None and at <= previous_at):
            raise ValueError("wire series is not monotonic")
        if previous is not None and at - previous_at > gap_ms:
            raise ValueError("wire series has an excessive gap")
        for direction in directions:
            counters = sample.get(direction, {})
            for key in ("bytes", "backlog", "drops"):
                value = counters.get(key)
                if type(value) is not int or value < 0:
                    raise ValueError(f"invalid wire {direction} {key}")
                if previous and key != "backlog" and value < previous[direction][key]:
                    raise ValueError(f"decreasing wire {direction} {key}")
        previous, previous_at = sample, at
    for due, boundary in boundaries.items():
        match = next((sample for sample in samples if sample["time_ms"] >= due), None)
        if match is None or match["time_ms"] > due + netns.STEP_LATE_MS:
            raise ValueError(f"wire series has no scored sample near {due} ms")
        if match != boundary:
            raise ValueError("wire series disagrees with scored counters")
def verify_phase_schedule(phases: list[dict], *, timestamp_key: str = "timestamp_ms",
                          schedule_key: str = "scheduled_ms", counter_key: str | None = "counter",
                          phase_key: str | None = "phase",
                          label: str = "impairment step") -> None:
    """Verify ordered phase evidence and its kernel-clock schedule."""
    previous = -1
    for index, phase in enumerate(phases):
        number = phase.get(phase_key) if phase_key is not None and isinstance(phase, dict) else index
        if not isinstance(phase, dict) or type(number) is not int or number <= previous:
            raise mismatch("phase", f"> {previous}", phase, "invalid Linux netem phase evidence")
        if counter_key is not None and type(phase.get(counter_key)) is not int:
            raise mismatch("phase", "counter and timestamp", phase, "incomplete Linux netem phase evidence")
        suffix = f" {number} requested_ms={phase.get('requested_ms')}" if phase_key is not None else f" {index}"
        check_schedule(f"{label}{suffix}", phase.get(schedule_key), phase.get(timestamp_key), netns.STEP_LATE_MS)
        previous = number
def interface_wire(interface: str) -> dict:
    """Return cumulative veth byte counters on the supervisor's clock."""
    stats = Path("/sys/class/net") / interface / "statistics"
    return {"timestamp_ms": now(),
            "up_bytes": int((stats / "tx_bytes").read_text()),
            "down_bytes": int((stats / "rx_bytes").read_text())}
class WireSeries(threading.Thread):
    """Record a cumulative wire reader at fixed absolute deadlines."""

    PERIOD_S = 0.01

    def __init__(self, path: Path, read=None, *, drain_ms=0):
        super().__init__(daemon=True)
        self._read = read or (lambda: interface_wire("veth-c"))
        self.row = self._read()
        self.error = None
        self._path = Path(path)
        self._drain_ms = drain_ms
        self._end_ms = None
        self._done = threading.Event()

    def run(self):
        try:
            with self._path.open("x") as stream:
                print(json.dumps(self.row), file=stream)
                deadline = time.monotonic()
                while not self._done.is_set():
                    deadline = max(deadline + self.PERIOD_S, time.monotonic())
                    self._done.wait(deadline - time.monotonic())
                    row = self._read()
                    if (row["timestamp_ms"] <= self.row["timestamp_ms"]
                            or any(row[key] < self.row[key] for key in row if key != "timestamp_ms")):
                        raise ValueError("wire counters regressed")
                    print(json.dumps(row), file=stream)
                    self.row = row
                    if self._end_ms is not None and row["timestamp_ms"] >= self._end_ms:
                        break
        except Exception as error:
            self.error = error

    def check(self):
        if self.error is not None:
            raise self.error

    def __enter__(self):
        self.start()
        return self

    def __exit__(self, error, *_):
        if error is None and self._drain_ms:
            self._end_ms = now() + self._drain_ms
        else:
            self._done.set()
        self.join()
def checked(function):
    """Keep the requested seed and cell in errors, even when the evidence names another."""
    @wraps(function)
    def check(cell, seed, *args, **kwargs):
        try:
            return function(cell, seed, *args, **kwargs)
        except (ValueError, KeyError, TypeError, IndexError, AttributeError) as error:
            context = f"cell={cell.path} seed={seed}"
            if isinstance(error, ValueError) and type(error) is not ValueError:
                error.add_note(context)
                raise
            raise ValueError(f"{context} {error}") from error
    return check
def verify_pids(pids, roles):
    """Reject unusable capture roots before a diagnostic seed can be reused."""
    if (not isinstance(pids, dict) or pids.keys() != roles
            or any(type(pid) is not int or pid <= 0 for pid in pids.values())
            or len(set(pids.values())) != len(roles)):
        raise mismatch("pids", f"distinct positive integers for {sorted(roles)}", pids, "invalid capture PIDs")
def verify_server(topology, role):
    """Only a relay or SFU has a separate server process inside the capture namespace."""
    if not isinstance(role, dict):
        raise mismatch("server host", "object", role, "invalid endpoint manifest")
    pid = role.get("server_pid")
    if topology in ("relay", "sfu", "playback-relay"):
        if type(pid) is not int or pid <= 0:
            raise mismatch("server_pid", "positive integer", pid, "missing or invalid server_pid")
    elif pid is not None:
        raise mismatch("server_pid", None, pid, "unexpected server_pid on a direct call")
@contextmanager
def process(command, **kwargs):
    """Kill the child if the supervisor stops first."""
    with subprocess.Popen(command, **kwargs) as child:
        try:
            yield child
        finally:
            if child.poll() is None:
                child.kill()
def check_exit(child):
    """Raise once a child has failed."""
    if child.poll() not in (0, None):
        raise subprocess.CalledProcessError(child.returncode, child.args)
def watch(*children):
    """Yield the children still running every 10 ms, and raise once one has failed."""
    while True:
        for child in children:
            check_exit(child)
        yield [child for child in children if child.returncode is None]
        time.sleep(0.01)
class PhaseSupervisor:
    """Run the peer in a new namespace, then the local role across the veth."""

    def __init__(self, links: dict[str, Link]):
        check_support()
        far = links["down"]
        if not far.namespace:
            raise ValueError("missing peer namespace")
        self.namespace = far.namespace
        self.interface = links["up"].interface
        setup(self.namespace, links["up"].interface, far.interface)

    def observer(self, transport, **controls):
        return FlowObserver(self.interface, self.namespace, transport, **controls)

    @contextmanager
    def peer(self, command: Command, *, announce: bool = False, env=None) -> Iterator[subprocess.Popen]:
        """Voice binds before the caller can start. A/V starts its clock before either role."""
        options = dict(stdout=subprocess.PIPE, bufsize=0) if announce else {}
        self.started = now()
        with process(["ip", "netns", "exec", self.namespace, *ROLE, *command], env=env, stdin=subprocess.DEVNULL, **options) as peer:
            yield peer

    def run(self, peer: subprocess.Popen, command: Command, *, env=None,
            read_anchor: Callable[[float], float | None], phases: int,
            scheduled: Callable[[int, float], float], apply: Callable[[int, float], bool],
            sample: Callable[[float], None] | None = None, caller_budget_ms: float | None = None,
            ) -> tuple[float | None, int, int]:
        """Return the anchor in ms, completed phase count and local PID.

        A/V drains either role and applies simultaneous changes before sampling.
        Voice has a whole-call budget and only the caller can start the drain.
        """
        caller = caller_budget_ms is not None
        started = now() if caller else self.started
        anchor = drain = None
        phase = 0
        with process([*ROLE, *command], env=env, stdin=subprocess.DEVNULL) as local:
            for running in watch(peer, local):
                if caller_budget_ms is not None and now() >= started + caller_budget_ms:
                    raise TimeoutError("Voice capture exceeded its profile deadline")
                if caller and local not in running and (phase < phases or not running):
                    break
                if anchor is None:
                    anchor = read_anchor(started)
                    if not caller and anchor is None and now() > started + STARTUP_MS:
                        raise TimeoutError("adapter did not start frame 0")
                if len(running) == 1 and (not caller or local not in running):
                    if drain is None:
                        drain = now() + BIND_MS
                    if now() >= drain:
                        raise TimeoutError("Voice agent did not drain after caller exit" if caller else
                                           "one adapter role outlived the other")
                if anchor is not None:
                    while phase < phases:
                        due = scheduled(phase, anchor)
                        if now() < due or not apply(phase, due):
                            break
                        phase += 1
                        if caller:  # Recheck the caller and live flow between Voice edges.
                            break
                    if sample:
                        sample(anchor)
                if not running:
                    break
        if caller:
            check_exit(peer)
        return anchor, phase, local.pid

