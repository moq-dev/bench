"""Split netns cross_traffic helpers."""

import json
import select
import subprocess
import sys
from .netns import (CROSS_TRAFFIC_PORT, CROSS_TRAFFIC_SOURCE_PORT, IMPAIRED_IP, PEER_IP, ROLE, STEP_LATE_MS, backlog, netem_qdisc, cross_traffic_spec, duration, media_counter, cross_traffic_counter, check_schedule, now)

def bottleneck_qdisc(queues):
    """Select the byte-bounded bottleneck, falling back to the netem queue."""
    candidates = [item for item in queues if item.get("kind") == "tbf"]
    if candidates:
        return candidates[-1]
    return netem_qdisc(queues)
def cross_traffic_counters(readings: dict, direction: str) -> dict:
    """Project an egress/ingress reading into media and TCP byte counters.

    ``readings`` is intentionally the raw shape returned by ``Link.batch`` so
    callers can retain kernel evidence and recheck it during publication.
    """
    outgoing = readings[direction]
    opposite = "down" if direction == "up" else "up"
    incoming = readings.get(opposite, {})
    egress = outgoing.get("egress_filters", outgoing.get("filters", []))
    ingress = incoming.get("ingress_filters", [])
    return {
        "media_offered": media_counter(egress),
        "cross_traffic_offered": cross_traffic_counter(egress),
        "media_delivered": media_counter(ingress) if ingress else {"bytes": 0, "packets": 0},
        "cross_traffic_delivered": cross_traffic_counter(ingress) if ingress else {"bytes": 0, "packets": 0},
    }
def cross_traffic_queue_bytes(config: dict, bits_per_second: int | None = None) -> int:
    """Return the configured FIFO depth in wire bytes."""
    if "rate" not in config:
        raise ValueError("cross_traffic requires a byte-bounded rate queue")
    rate = config["rate"]
    bits_per_second = bits_per_second or rate["bits_per_second"]
    return round(backlog(rate, bits_per_second))

class TroughTracker:
    """Track a post-fill, post-drop FIFO trough from timestamped qdisc reads."""

    def __init__(self, queue_bytes: int, stop_ms: float, *, fill_ratio: float = .8):
        if type(queue_bytes) is not int or queue_bytes <= 0:
            raise ValueError("queue_bytes must be a positive integer")
        if type(stop_ms) not in (int, float):
            raise ValueError("stop_ms must be numeric")
        if not 0 < fill_ratio <= 1:
            raise ValueError("fill_ratio must be between zero and one")
        self.queue_bytes = queue_bytes
        self.stop_ms = stop_ms
        self.fill_bytes = fill_ratio * queue_bytes
        self.armed = False
        self.saw_drop = False
        self.saw_fall = False
        self.post_drop_samples = 0
        self.trough = queue_bytes
        self._drops = 0

    def observe(self, backlog_bytes: int, drops: int, sampled_at_ms: float) -> bool:
        """Consume one qdisc read, returning whether it contributed to trough."""
        if type(backlog_bytes) is not int or backlog_bytes < 0:
            raise ValueError("invalid cross-traffic queue backlog")
        if type(drops) is not int or drops < 0:
            raise ValueError("invalid cross-traffic queue drops")
        if type(sampled_at_ms) not in (int, float):
            raise ValueError("sampled_at_ms must be numeric")
        if sampled_at_ms >= self.stop_ms:
            return False
        if drops < self._drops:
            raise ValueError("cross-traffic queue drops moved backwards")
        previous_drops = self._drops
        self._drops = drops
        drop_sample = drops > previous_drops
        if not self.armed:
            if backlog_bytes >= self.fill_bytes:
                self.armed = True
            if self.armed and drop_sample:
                self.saw_drop = True
            return False
        if drop_sample:
            self.saw_drop = True
            return False
        if not self.saw_drop:
            return False
        self.post_drop_samples += 1
        self.trough = min(self.trough, backlog_bytes)
        if backlog_bytes < self.fill_bytes:
            self.saw_fall = True
        return True

    def result(self) -> int:
        """Return the measured trough, rejecting vacuous or incomplete windows."""
        if not self.armed:
            raise ValueError("cross-traffic queue never reached the fill floor")
        if not self.saw_drop:
            raise ValueError("cross-traffic queue observed no tbf drop after fill")
        if not self.post_drop_samples:
            raise ValueError("cross-traffic queue has no post-drop sample")
        if not self.saw_fall:
            raise ValueError("cross-traffic queue has no post-drop fall")
        return self.trough

def cross_traffic_schedule(config: dict, anchor_ms: float, *, pre_fill_ms: float = 1000) -> tuple[float, float]:
    """Resolve a profile window against the runner's monotonic anchor.

    ``pre_fill = true`` uses a one-second lead-in.  A duration gives callers a
    deterministic lead-in calibrated for the queue, while ``false`` leaves the
    declared start edge unchanged.
    """
    spec = cross_traffic_spec(config)
    if spec is None:
        raise ValueError("cross traffic is not configured")
    lead = 0
    if spec["pre_fill"] is True:
        lead = pre_fill_ms
    elif isinstance(spec["pre_fill"], str):
        lead = duration(spec["pre_fill"]) * 1000
    start = anchor_ms + spec["start"] * 1000 - lead
    stop = anchor_ms + spec["stop"] * 1000
    if start < 0:
        raise ValueError("cross-traffic pre-fill starts before the monotonic clock")
    return start, stop
def verify_cross_traffic_evidence(evidence: dict, config: dict, direction: str | None = None) -> None:
    """Fail closed on the receipt emitted for one competing TCP flow."""
    spec = cross_traffic_spec(config)
    if spec is None:
        raise ValueError("cross traffic is not configured")
    if direction is not None and evidence.get("direction") != direction:
        raise ValueError("cross-traffic evidence direction mismatch")
    for key, expected in (("protocol", "tcp"), ("cc", "cubic"),
                          ("port", CROSS_TRAFFIC_PORT), ("flows", spec["flows"])):
        if expected is not None and evidence.get(key) != expected:
            raise ValueError(f"cross-traffic evidence {key} mismatch")
    check_schedule("cross-traffic start", evidence.get("scheduled_start_ms"), evidence.get("actual_start_ms"), STEP_LATE_MS)
    check_schedule("cross-traffic stop", evidence.get("scheduled_stop_ms"), evidence.get("actual_stop_ms"), STEP_LATE_MS)
    queue = cross_traffic_queue_bytes(config)
    if evidence.get("queue_bytes") != queue:
        raise ValueError("cross-traffic queue_bytes mismatch")
    if type(evidence.get("offered_bytes")) is not int or evidence["offered_bytes"] <= 0:
        raise ValueError("cross-traffic offered_bytes must be positive")
    if type(evidence.get("delivered_bytes")) is not int or evidence["delivered_bytes"] <= 0:
        raise ValueError("cross-traffic delivered_bytes must be positive")
    if evidence.get("peak_backlog_bytes", -1) < spec["min_peak_backlog_ratio"] * queue:
        raise ValueError("cross-traffic peak backlog floor failed")
    ratio = spec["min_start_backlog_ratio"]
    if ratio is not None and evidence.get("start_backlog_bytes", -1) < ratio * queue:
        raise ValueError("cross-traffic start backlog floor failed")
_CROSS_TRAFFIC_SENDER = r'''
import json, select, socket, struct, sys, time
source, target, ports, flows, start_ms, connect_timeout = (sys.argv[1], sys.argv[2], int(sys.argv[3]),
                                                           int(sys.argv[4]), float(sys.argv[5]), float(sys.argv[6]))
initial_stop_ms = None if sys.argv[7] == "" else float(sys.argv[7])
stop_ms = initial_stop_ms
def read_stop():
    global stop_ms
    if select.select([sys.stdin], [], [], 0)[0]:
        line = sys.stdin.readline()
        if line.startswith("stop "):
            stop_ms = float(line.split()[1])
while stop_ms is None or time.monotonic_ns() / 1e6 < stop_ms:
    read_stop()
    now = time.monotonic_ns() / 1e6
    if now >= start_ms:
        break
    select.select([sys.stdin], [], [], min(.05, max(0, (start_ms - now) / 1000)))
read_stop()
if stop_ms is not None and time.monotonic_ns() / 1e6 >= stop_ms:
    raise RuntimeError('cross-traffic sender missed its start edge')
sockets, offered = [], 0
try:
    actual_start = None
    for index in range(flows):
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.settimeout(connect_timeout)
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_CONGESTION, b'cubic')
        sock.bind((source, ports + index))
        if index == 0:
            actual_start = time.monotonic_ns() / 1e6
        sock.connect((target, 19231))
        sock.setblocking(False)
        sockets.append(sock)
    payload = bytes(65536)
    while stop_ms is None or time.monotonic_ns() / 1e6 < stop_ms:
        read_stop()
        for sock in sockets:
            try:
                count = sock.send(payload)
                offered += count
            except (BlockingIOError, InterruptedError):
                select.select([sys.stdin], [sock], [], .01)
except Exception as error:
    print(json.dumps({'error': repr(error)}), flush=True)
    raise
finally:
    for sock in sockets:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack('ii', 1, 0))
        sock.close()
print(json.dumps({'actual_start_ms': actual_start, 'actual_stop_ms': time.monotonic_ns() / 1e6,
                  'offered_bytes': offered}), flush=True)
'''
_CROSS_TRAFFIC_SINK = r'''
import json, select, selectors, socket, sys, time
bind_ip, source_ip, ports, flows = sys.argv[1], sys.argv[2], int(sys.argv[3]), int(sys.argv[4])
stop_ms = None if sys.argv[5] == "" else float(sys.argv[5])
server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
server.bind((bind_ip, 19231))
server.listen(64)
server.setblocking(False)
print(json.dumps({'ready': True}), flush=True)
selector = selectors.DefaultSelector()
selector.register(server, selectors.EVENT_READ)
sockets = set()
try:
    while stop_ms is None or time.monotonic_ns() / 1e6 < stop_ms:
        if select.select([sys.stdin], [], [], 0)[0]:
            line = sys.stdin.readline()
            if line.startswith("stop "):
                stop_ms = float(line.split()[1])
                continue
        for key, _ in selector.select(.05):
            if key.fileobj is server:
                sock, address = server.accept()
                if address[0] != source_ip or address[1] not in range(ports, ports + flows):
                    sock.close()
                    raise RuntimeError(f'unexpected cross-traffic peer {address!r}')
                sock.setblocking(False)
                sockets.add(sock)
                selector.register(sock, selectors.EVENT_READ)
            else:
                try:
                    if not key.fileobj.recv(65536):
                        selector.unregister(key.fileobj); sockets.discard(key.fileobj); key.fileobj.close()
                except BlockingIOError:
                    pass
                except ConnectionResetError:
                    selector.unregister(key.fileobj); sockets.discard(key.fileobj); key.fileobj.close()
finally:
    for sock in sockets: sock.close()
    server.close()
'''
class CrossTraffic:
    """Runner-owned TCP Cubic bulk flow sharing a profile's FIFO bottleneck."""

    def __init__(self, namespace: str, direction: str, config: dict, links: dict[str, "Link"]):
        if direction not in ("up", "down"):
            raise ValueError(f"unsupported cross-traffic direction: {direction}")
        self.namespace = namespace
        self.direction = direction
        self.config = cross_traffic_spec(config)
        if self.config is None:
            raise ValueError("cross traffic is not configured")
        self.links = links
        self.profile = config
        self.flows = self.config["flows"]
        self.ports = CROSS_TRAFFIC_SOURCE_PORT
        self.source = IMPAIRED_IP if direction == "up" else PEER_IP
        self.target = PEER_IP if direction == "up" else IMPAIRED_IP
        self.sender = self.sink = None
        self.started_ms = self.stopped_ms = None
        self.peak_backlog_bytes = 0
        self.start_backlog_bytes = None
        self._sender_report = None

    def bind(self, scheduled_stop_ms: float | None = None):
        """Bind the receiver before an anchor or adapter launch."""
        if self.sink is not None:
            return
        sink_args = [sys.executable, "-c", _CROSS_TRAFFIC_SINK, self.target, self.source, str(self.ports),
                     str(self.flows), "" if scheduled_stop_ms is None else str(scheduled_stop_ms + STEP_LATE_MS)]
        sink_namespace = self.namespace if self.direction == "up" else None
        sink_command = ["ip", "netns", "exec", sink_namespace, *ROLE, *sink_args] if sink_namespace else [*ROLE, *sink_args]
        self.sink = subprocess.Popen(sink_command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     stderr=subprocess.PIPE, text=True)
        if self.sink.stdout is None or not select.select([self.sink.stdout], [], [], STEP_LATE_MS / 1000)[0]:
            self.sink.kill()
            self.sink.wait()
            stderr = self.sink.stderr.read() if self.sink.stderr else ""
            raise RuntimeError(f"cross-traffic sink failed to bind: {stderr}")
        if not self.sink.stdout.readline().strip():
            raise RuntimeError("cross-traffic sink did not announce readiness")
        self.scheduled_stop_ms = scheduled_stop_ms

    def start_sender(self, scheduled_start_ms: float, scheduled_stop_ms: float | None = None):
        if self.sender is not None:
            raise RuntimeError("cross traffic already started")
        if self.sink is None:
            self.bind(scheduled_stop_ms)
        rate = self.profile["rate"]["bits_per_second"]
        connect_timeout = max(2.0, 1.0 + 2.0 * cross_traffic_queue_bytes(self.profile) * 8 / rate)
        sender_args = [sys.executable, "-c", _CROSS_TRAFFIC_SENDER, self.source, self.target,
                       str(self.ports), str(self.flows), str(scheduled_start_ms), str(connect_timeout),
                       "" if scheduled_stop_ms is None else str(scheduled_stop_ms)]
        sender_namespace = self.namespace if self.direction == "down" else None
        sender_command = ["ip", "netns", "exec", sender_namespace, *ROLE, *sender_args] if sender_namespace else [*ROLE, *sender_args]
        self.sender = subprocess.Popen(sender_command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                       stderr=subprocess.PIPE, text=True)
        self.scheduled_start_ms, self.scheduled_stop_ms = scheduled_start_ms, scheduled_stop_ms

    def start(self, scheduled_start_ms: float, scheduled_stop_ms: float):
        if self.sender is not None:
            raise RuntimeError("cross traffic already started")
        self.bind(scheduled_stop_ms)
        self.start_sender(scheduled_start_ms, scheduled_stop_ms)

    def prefill(self, scheduled_stop_ms: float | None = None):
        """Start a deterministic fill before an anchor is observed."""
        self.bind(scheduled_stop_ms)
        self.start_sender(now(), scheduled_stop_ms)

    def mark_anchor(self, reading: dict, anchor_ms: float):
        """Record the queue depth at the measured anchor for a pre-fill run."""
        queue = bottleneck_qdisc(reading[self.direction]["qdiscs"])
        value = queue.get("backlog", 0)
        if type(value) is not int or value < 0:
            raise ValueError("invalid cross-traffic anchor backlog")
        self.start_backlog_bytes = value
        self.anchor_ms = anchor_ms
        if self.scheduled_stop_ms is None:
            self.schedule_stop(anchor_ms + self.config["stop"] * 1000)

    def schedule_stop(self, scheduled_stop_ms: float):
        """Send an anchor-relative stop edge to a pre-filled flow."""
        if self.sender is None or self.sink is None:
            raise RuntimeError("cross traffic is not running")
        if self.scheduled_stop_ms is not None and scheduled_stop_ms != self.scheduled_stop_ms:
            raise RuntimeError("cross-traffic stop edge is already scheduled")
        self.scheduled_stop_ms = scheduled_stop_ms
        for process in (self.sender, self.sink):
            if process.stdin is None:
                raise RuntimeError("cross-traffic control pipe is unavailable")
            process.stdin.write(f"stop {scheduled_stop_ms + (STEP_LATE_MS if process is self.sink else 0)}\n")
            process.stdin.flush()

    def sample(self, reading: dict, *, at_ms: float | None = None):
        """Record queue fill from a raw link reading while the flow is active."""
        if self.sender is None:
            return
        if self.sink is not None and self.sink.poll() not in (None, 0):
            stderr = self.sink.stderr.read() if self.sink.stderr else ""
            raise RuntimeError(f"cross-traffic sink rejected a peer: {stderr}")
        at_ms = now() if at_ms is None else at_ms
        queue = bottleneck_qdisc(reading[self.direction]["qdiscs"])
        backlog_bytes = queue.get("backlog", 0)
        if type(backlog_bytes) is not int or backlog_bytes < 0:
            raise ValueError("invalid cross-traffic queue backlog")
        if self.started_ms is None and at_ms >= self.scheduled_start_ms:
            self.started_ms = at_ms
        if self.started_ms is not None:
            self.peak_backlog_bytes = max(self.peak_backlog_bytes, backlog_bytes)

    def stop(self):
        if self.sender is None:
            return
        if self.scheduled_stop_ms is None:
            self.schedule_stop(now())
        try:
            stdout, stderr = self.sender.communicate(timeout=max(1, STEP_LATE_MS / 1000))
        except subprocess.TimeoutExpired:
            self.sender.kill()
            stdout, stderr = self.sender.communicate()
            raise TimeoutError("cross-traffic sender missed its stop edge")
        if self.sender.returncode != 0:
            raise subprocess.CalledProcessError(self.sender.returncode, self.sender.args, stdout, stderr)
        lines = [line for line in stdout.splitlines() if line]
        if not lines:
            raise ValueError("cross-traffic sender emitted no evidence")
        self._sender_report = json.loads(lines[-1])
        if "error" in self._sender_report:
            raise ValueError(f"cross-traffic sender failed: {self._sender_report['error']}")
        self.stopped_ms = self._sender_report["actual_stop_ms"]
        if self.sink is not None:
            # The sink receives its own stop edge and exits without blocking the
            # supervisor's wire sampler while the bottleneck drains.
            sink_status = self.sink.poll()
            if sink_status not in (None, 0):
                stderr = self.sink.stderr.read() if self.sink.stderr else ""
                raise RuntimeError(f"cross-traffic sink failed: {stderr}")
            if sink_status is not None:
                self.sink.wait()
        self.sender = None

    def evidence(self, offered_bytes: int | None = None, delivered_bytes: int | None = None):
        if self._sender_report is None:
            raise ValueError("cross-traffic is not stopped")
        evidence = {
            "direction": self.direction, "protocol": "tcp", "cc": "cubic", "port": CROSS_TRAFFIC_PORT,
            "flows": self.flows, "queue_bytes": cross_traffic_queue_bytes(self.profile),
            "scheduled_start_ms": self.scheduled_start_ms, "actual_start_ms": self._sender_report["actual_start_ms"],
            "scheduled_stop_ms": self.scheduled_stop_ms, "actual_stop_ms": self._sender_report["actual_stop_ms"],
            "offered_bytes": self._sender_report["offered_bytes"] if offered_bytes is None else offered_bytes,
            "delivered_bytes": 0 if delivered_bytes is None else delivered_bytes,
            "peak_backlog_bytes": self.peak_backlog_bytes,
        }
        if self.start_backlog_bytes is not None:
            evidence["start_backlog_bytes"] = self.start_backlog_bytes
        verify_cross_traffic_evidence(evidence, self.profile, self.direction)
        return evidence

