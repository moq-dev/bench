"""Unprivileged Linux namespace pair joined by one veth, with tc netem impairment."""

import ctypes
import json
import math
import platform
import re
import select
import socket
import struct
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterator, Sequence
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from functools import cached_property, wraps
from pathlib import Path

# The private PID namespace reaps every process in the tree with its first one.
UNSHARE = ("unshare", "-Urmn", "--pid", "--fork", "--kill-child")
IMPAIRED_IP = "10.231.0.1"
PEER_IP = "10.231.0.2"
REBOUND_IP = "10.231.0.3"
# The listener is deliberately outside Linux's normal ephemeral range.  Keeping
# it on the existing veth addresses lets the runner prove that the competing
# flow used the same bottleneck as media without changing ICE candidate sets.
CROSS_TRAFFIC_PORT = 19231
CROSS_TRAFFIC_SOURCE_PORT = CROSS_TRAFFIC_PORT + 1
MAX_CROSS_TRAFFIC_FLOWS = 64
DEFAULT_MIN_PEAK_BACKLOG_RATIO = 0.8
ETHERNET = 14
FRAME = 1500 + ETHERNET
# Nominal datagram for the one limit netem counts in packets.
PACKET = 1200
# Far above every profile, so these stages only segment, order and delay.
LINE_RATE = "100gbit"
LINE_LIMIT = 100_000
# Coarse, because the host monitor already voids a supervisor that waited for the CPU.
STEP_LATE_MS = 1000
# Wire-series readers run more frequently than impairment steps.  Keep the
# cadence and the accepted gap in one place for every harness using the veth.
WIRE_MS = 100
WIRE_GAP_MS = 150


def netem_seed(profile: dict, direction: str) -> int:
    """Derive an independent reverse loss stream for wireless A/V profiles."""
    seed = profile["seed"]
    if profile["name"] in {"3g", "lossy-wifi"} and "rate" not in profile[direction]:
        return seed ^ 0x5A17
    return seed


def verify_backend(key: str, name) -> None:
    """Require a named software codec implementation on the capture host."""
    if not isinstance(name, str) or name.strip().lower() in ("", "unknown", "n/a"):
        raise mismatch(key, "observed backend", name, f"missing {key} backend")
    if re.search(r"va[-_ ]?api|nvdec|nvenc|v4l2|videotoolbox|mediacodec|d3d11|cuda|qsv|dxva|hardware", name, re.I):
        raise mismatch(key, "software backend", name, f"hardware {key} backend")


@dataclass(frozen=True)
class Link:
    """One veth end. Its egress queue impairs the direction it sends."""

    interface: str
    namespace: str | None = None

    def _args(self):
        return ("-n", self.namespace) if self.namespace else ()

    @cached_property
    def _shell(self):
        return subprocess.Popen(["tc", *self._args(), "-j", "-s", "-batch", "-"],
                                stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)

    def batch(self, *commands):
        """Run tc commands back to back, and return what each `show` among them printed.

        One process stays open for them all. A new one waits for a CPU several times before
        it reaches the kernel, which held a 500 ms blackout open for up to 1.6 s on a busy host.
        """
        # A change prints nothing, so a last query confirms it. tc exits at the first error.
        commands = [*commands, ("qdisc", "show", "dev", self.interface)]
        self._shell.stdin.write("".join(" ".join(map(str, command)) + "\n" for command in commands))
        self._shell.stdin.flush()
        shown = [self._shell.stdout.readline() for command in commands if command[1] == "show"]
        if not all(shown):
            raise subprocess.CalledProcessError(self._shell.wait(), commands)
        return [json.loads(line) for line in shown]

    def tc(self, action, *args):
        """Change this end's queue, failing on anything the kernel rejects."""
        self.batch(("qdisc", action, "dev", self.interface, *args))

    @cached_property
    def _ip(self):
        # Keep the complete raw link report on both ends, including the end
        # whose sysfs is mounted in another network namespace.
        return subprocess.Popen(["ip", *self._args(), "-j", "-s", "-batch", "-"],
                                stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)

    def ip(self, *commands):
        """Apply changes, then read one JSON query as their acknowledgement."""
        self._ip.stdin.write("".join(command + "\n" for command in commands))
        self._ip.stdin.flush()
        line = self._ip.stdout.readline()
        if not line:
            raise subprocess.CalledProcessError(self._ip.wait(), commands)
        item, = json.loads(line)
        return item

    def count_egress(self, *, cross_traffic=False):
        """Count wire bytes before any queue can drop them.

        The regular matchall counter remains the media counter used by old
        profiles.  Cross-traffic profiles install terminating TCP port filters
        before it, so bytes on port ``CROSS_TRAFFIC_PORT`` cannot be mistaken
        for encoded media.  The same filters are installed on ingress to count
        bytes after the impaired queue delivered them.
        """
        commands = [("qdisc", "add", "dev", self.interface, "clsact")]
        if cross_traffic:
            commands.extend((
                ("filter", "add", "dev", self.interface, "egress", "pref", "10", "protocol", "ip",
                 "flower", "ip_proto", "tcp", "dst_port", str(CROSS_TRAFFIC_PORT), "action", "pass"),
                ("filter", "add", "dev", self.interface, "egress", "pref", "11", "protocol", "ip",
                 "flower", "ip_proto", "tcp", "src_port", str(CROSS_TRAFFIC_PORT), "action", "pass"),
                ("filter", "add", "dev", self.interface, "egress", "pref", "20", "matchall", "action", "pass"),
                ("filter", "add", "dev", self.interface, "ingress", "pref", "10", "protocol", "ip",
                 "flower", "ip_proto", "tcp", "dst_port", str(CROSS_TRAFFIC_PORT), "action", "pass"),
                ("filter", "add", "dev", self.interface, "ingress", "pref", "11", "protocol", "ip",
                 "flower", "ip_proto", "tcp", "src_port", str(CROSS_TRAFFIC_PORT), "action", "pass"),
                ("filter", "add", "dev", self.interface, "ingress", "pref", "20", "matchall", "action", "pass"),
            ))
        else:
            commands.append(("filter", "add", "dev", self.interface, "egress", "matchall", "action", "pass"))
        self.batch(*commands)

    @property
    def egress(self):
        return ("filter", "show", "dev", self.interface, "egress")

    @property
    def ingress(self):
        return ("filter", "show", "dev", self.interface, "ingress")

    def counters(self, *, filters=False):
        """Read the raw interface and queue counters, outermost queue first."""
        link = self.ip(f"link show dev {self.interface}")
        commands = [("qdisc", "show", "dev", self.interface)]
        if filters:
            commands.extend((self.egress, self.ingress))
        readings = self.batch(*commands)
        result = dict(link=link, qdiscs=readings[0])
        if filters:
            result.update(egress_filters=readings[1], ingress_filters=readings[2])
        return result


def offered(filters):
    """Read the media action's pre-drop counters.

    ``count_egress()`` without cross traffic has one action.  With the
    port-filtered layout, preference 20 is the terminating media action.
    """
    counters = filter_counters(filters)
    if 20 in counters:
        return counters[20]
    if len(counters) != 1:
        raise ValueError("media counter is ambiguous")
    return next(iter(counters.values()))


def filter_counters(filters):
    """Return tc action counters keyed by filter preference."""
    result = {}
    for item in filters:
        actions = item.get("options", {}).get("actions", [])
        if not actions:
            continue
        # iproute2 omits preference 0 for the legacy single matchall filter.
        # Keep accepting that representation so old receipts remain readable.
        pref = item.get("pref", 0)
        if type(pref) is str and pref.isdecimal():
            pref = int(pref)
        if type(pref) is not int:
            raise ValueError(f"tc counter has no preference: {item}")
        if len(actions) != 1 or not isinstance(actions[0].get("stats"), dict):
            raise ValueError(f"tc counter has unsupported actions: {item}")
        stats = actions[0]["stats"]
        result[pref] = {key: stats[key] for key in ("bytes", "packets")}
    return result


def media_counter(filters):
    """Return the non-TCP-port-filtered counter from a clsact report."""
    counters = filter_counters(filters)
    if 20 in counters:
        return counters[20]
    return offered(filters)


def cross_traffic_counter(filters):
    """Return the two port-filtered TCP counters summed without double counting."""
    counters = filter_counters(filters)
    values = [counters[pref] for pref in (10, 11) if pref in counters]
    if not values:
        return {"bytes": 0, "packets": 0}
    return {key: sum(value[key] for value in values) for key in ("bytes", "packets")}


def reject_cross_traffic_port(address: str, field: str = "endpoint") -> None:
    """Reject an adapter endpoint that attempts to use the runner's port."""
    host, _, raw_port = str(address).rpartition(":")
    if raw_port.isdecimal() and int(raw_port) == CROSS_TRAFFIC_PORT:
        raise ValueError(f"{field} uses reserved TCP port {CROSS_TRAFFIC_PORT}: {address}")


def netem_qdisc(queues):
    """Select the installed netem qdisc from a raw `tc -j` response."""
    queue, = [item for item in queues if item.get("kind") == "netem"]
    return queue


def qdisc_counters(link: Link) -> dict:
    """Return the shared raw interface and netem counters for one veth end."""
    raw = link.counters()
    return {"tx_bytes": raw["link"]["stats64"]["tx"]["bytes"],
            "qdisc": netem_qdisc(raw["qdiscs"])}


def check_support():
    """Require a tc and kernel that seed netem, and a kernel that counts a tbf backlog right.

    Until 6.13, tbf subtracted a batched UDP send from its backlog without ever adding it.
    """
    try:
        version = subprocess.check_output(["tc", "-V"], text=True, stderr=subprocess.STDOUT)
    except (FileNotFoundError, subprocess.CalledProcessError) as error:
        raise RuntimeError("netem seed requires iproute2 tc >= 6.7") from error
    iproute = re.search(r"iproute2-(\d+)\.(\d+)", version)
    kernel = re.match(r"(\d+)\.(\d+)", platform.release())
    if not iproute or not kernel or (int(iproute[1]), int(iproute[2])) < (6, 7) or (int(kernel[1]), int(kernel[2])) < (6, 13):
        raise RuntimeError("impairment requires Linux kernel >= 6.13 and iproute2 >= 6.7")
    low, high = (int(value) for value in Path("/proc/sys/net/ipv4/ip_local_port_range").read_text().split())
    if low <= CROSS_TRAFFIC_PORT <= high or low <= CROSS_TRAFFIC_SOURCE_PORT <= high:
        raise RuntimeError(f"cross-traffic ports overlap ip_local_port_range {low}-{high}")
    congestion = Path("/proc/sys/net/ipv4/tcp_available_congestion_control").read_text().split()
    if "cubic" not in congestion:
        raise RuntimeError("Linux TCP Cubic is unavailable")
    # ``flower`` is the only port matcher whose JSON stats expose a stable
    # preference and byte count on supported kernels.  Probe help rather than
    # installing a filter here, because this function runs before veth setup.
    try:
        help_text = subprocess.check_output(["tc", "filter", "add", "flower", "help"], text=True, stderr=subprocess.STDOUT)
    except subprocess.CalledProcessError as error:
        help_text = error.output or ""
    if "flower" not in help_text or "dst_port" not in help_text:
        raise RuntimeError("tc flower filters are unavailable")


def setup(namespace, near, far):
    """Join the calling namespace to a new named one. Neither has another route."""
    # unshare already created the calling namespace. The private mount keeps the
    # name local to this run, and sysfs must see the new network namespace.
    subprocess.run(["sh", "-ec", """
        mount --make-rprivate /
        if [ -d /run/netns ]; then
            mount -t tmpfs tmpfs /run/netns
        else
            mount -t tmpfs tmpfs /run
            mkdir -p /run/netns
        fi
        # All endpoints are numeric. With /run private, a dangling resolv.conf
        # would make libc send DNS to a nonexistent resolver on loopback.
        echo 'hosts: files' > /run/netns/nsswitch.conf
        mount --bind /run/netns/nsswitch.conf /etc/nsswitch.conf
        rm /run/netns/nsswitch.conf
        mount -t sysfs sysfs /sys
        ip netns add "$1"
        ip link add "$2" type veth peer name "$3" netns "$1"
        # netem counts queue entries, so an offloaded TCP batch would occupy one
        # slot and share one loss draw. `split` does the same for UDP.
        ip link set "$2" gso_max_segs 1
        ip -n "$1" link set "$3" gso_max_segs 1
        ip addr add "$4/29" dev "$2"
        ip -n "$1" addr add "$5/29" dev "$3"
        # IPv6 discovery would send at random times, passing for media after a
        # step and taking draws from the seeded loss.
        ip link set "$2" addrgenmode none
        ip -n "$1" link set "$3" addrgenmode none
        ip link set lo up
        ip -n "$1" link set lo up
        ip link set "$2" up
        ip -n "$1" link set "$3" up
        # Impaired ARP could expire a neighbor and black out the clean direction,
        # and would take draws from the seeded loss. Voice rebinds to "$6".
        near=$(cat /sys/class/net/"$2"/address)
        far=$(ip netns exec "$1" cat /sys/class/net/"$3"/address)
        ip neigh add "$5" lladdr "$far" dev "$2" nud permanent
        for address in "$4" "$6"; do
            ip -n "$1" neigh add "$address" lladdr "$near" dev "$3" nud permanent
        done
    """, "setup", namespace, near, far, IMPAIRED_IP, PEER_IP, REBOUND_IP], check=True)


def duration(value):
    """Parse a profile duration into seconds."""
    if not isinstance(value, str):
        raise ValueError("netem duration must be a string")
    if value.endswith("ms"):
        return float(value[:-2]) / 1000
    if value.endswith("s"):
        return float(value[:-1])
    raise ValueError(f"unsupported netem duration: {value}")


def delay(config):
    """Translate propagation delay, jitter and loss into netem options."""
    # tc would read a bare number as microseconds.
    for name in ("delay", "jitter"):
        duration(config.get(name) or "0s")
    options = ["delay", config["delay"]]
    if config.get("jitter") is not None:
        model = config.get("jitter_model", "normal")
        model = {"gaussian": "normal"}.get(model, model)
        if model not in {"uniform", "normal", "pareto", "paretonormal"}:
            raise ValueError(f"unsupported netem jitter model: {model}")
        options += [config["jitter"], "distribution", model]
    loss = config.get("loss", 0)
    if type(loss) not in (int, float) or not 0 <= loss <= 1:
        raise ValueError("netem loss must be a probability between zero and one")
    if loss:
        options += ["loss", f"{loss * 100:g}%"]
    return options


def slot(batch):
    """Translate scheduler grants into netem slots."""
    if type(batch) is not dict or type(batch.get("count")) is not int or batch["count"] <= 0:
        raise ValueError("netem batch.count must be a positive integer")
    return ["slot", batch["window"], batch["window"], "packets", str(batch["count"])]


def backlog(rate, bits_per_second):
    """Return the bytes that take the profile's `queue` to send at the current rate."""
    if type(bits_per_second) is not int or bits_per_second <= 0 or type(rate["burst"]) is not int or rate["burst"] <= 0:
        raise ValueError("rate needs a positive bits_per_second and a burst in bytes")
    return bits_per_second * duration(rate["queue"]) / 8


def cross_traffic_spec(config: dict) -> dict | None:
    """Validate and normalize a runner-owned TCP Cubic profile section."""
    value = config.get("cross_traffic")
    if value is None:
        return None
    if not isinstance(value, dict):
        raise ValueError("cross_traffic must be an object")
    unknown = set(value) - {"protocol", "cc", "start", "stop", "flows", "pre_fill",
                             "min_peak_backlog_ratio", "min_start_backlog_ratio"}
    if unknown:
        raise ValueError(f"unsupported cross_traffic fields: {sorted(unknown)}")
    if value.get("protocol", "tcp") != "tcp":
        raise ValueError("cross_traffic.protocol must be tcp")
    if value.get("cc", "cubic") != "cubic":
        raise ValueError("cross_traffic.cc must be cubic")
    for key in ("start", "stop"):
        if key not in value:
            raise ValueError(f"cross_traffic.{key} is required")
        duration(value[key])
    start, stop = duration(value["start"]), duration(value["stop"])
    if start < 0 or stop <= start:
        raise ValueError("cross_traffic.stop must be after a non-negative start")
    flows = value.get("flows", 1)
    if type(flows) is not int or not 1 <= flows <= MAX_CROSS_TRAFFIC_FLOWS:
        raise ValueError(f"cross_traffic.flows must be an integer from 1 to {MAX_CROSS_TRAFFIC_FLOWS}")
    pre_fill = value.get("pre_fill", False)
    if type(pre_fill) is not bool and not isinstance(pre_fill, str):
        raise ValueError("cross_traffic.pre_fill must be a boolean or duration")
    if isinstance(pre_fill, str) and duration(pre_fill) < 0:
        raise ValueError("cross_traffic.pre_fill must be non-negative")
    ratios = {}
    for key, default in (("min_peak_backlog_ratio", DEFAULT_MIN_PEAK_BACKLOG_RATIO),
                         ("min_start_backlog_ratio", None)):
        ratio = value.get(key, default)
        if ratio is not None and (type(ratio) not in (int, float) or not math.isfinite(ratio) or not 0 <= ratio <= 1):
            raise ValueError(f"cross_traffic.{key} must be between zero and one")
        ratios[key] = ratio
    return {
        "protocol": "tcp", "cc": "cubic", "start": start, "stop": stop,
        "flows": flows, "pre_fill": pre_fill,
        "min_peak_backlog_ratio": ratios["min_peak_backlog_ratio"],
        "min_start_backlog_ratio": ratios["min_start_backlog_ratio"],
    }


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


def bottleneck(config, bits_per_second, seed):
    """Bound the queue by bytes, or as packets when grants must follow the rate."""
    rate = config["rate"]
    queue = round(backlog(rate, bits_per_second))
    if rate["burst"] + ETHERNET < FRAME or queue < FRAME:
        raise ValueError("rate burst and queue must each hold a full packet")
    if "batch" not in config:
        return ["tbf", "rate", f"{bits_per_second}bit", "burst", rate["burst"] + ETHERNET, "limit", queue]
    if rate["burst"] + ETHERNET != FRAME:
        raise ValueError("netem serializes single packets, so batch cannot take a larger burst")
    # A token bucket behind the slots would smooth the grants out again.
    return ["netem", "limit", round(queue / PACKET), "rate", f"{bits_per_second}bit",
            *slot(config["batch"]), "seed", seed]


def packet_queue(config, bits_per_second=None, seed=None):
    """Put a whole Voice profile in one netem, which bounds its queue by packets."""
    if "cross_traffic" in config:
        raise ValueError("cross_traffic profiles require impair()'s byte-bounded tbf queue")
    options = ["netem", *delay(config)]
    if "rate" in config:
        rate = config["rate"]
        bits_per_second = bits_per_second or rate["bits_per_second"]
        # netem has no token bucket, so the queue holds at least a burst instead.
        options += ["limit", max(1, round(backlog(rate, bits_per_second) / PACKET), -(-rate["burst"] // PACKET)),
                    "rate", f"{bits_per_second}bit"]
    elif bits_per_second:
        raise ValueError("steps need a rate")
    if "batch" in config:
        options += slot(config["batch"])
    if seed is not None:
        options += ["seed", seed]
    return options


def split(link):
    """Queue single wire packets, so each gets its own place and loss draw.

    A UDP GSO buffer reaches the queue whole whatever the device allows, and tbf
    splits what exceeds its burst. tbf alone is not enough: it reports a fully
    lost TCP batch as a local drop, not as wire loss, so `setup` limits those.
    """
    link.tc("add", "root", "handle", "1:", "tbf", "rate", LINE_RATE, "burst", FRAME, "limit", LINE_LIMIT * FRAME)


def impair(link, config, seed):
    """Install one direction's profile, refusing any field it cannot apply."""
    unknown = config.keys() - {"delay", "jitter", "jitter_model", "loss", "rate", "batch", "steps", "cross_traffic"}
    if "cross_traffic" in config:
        cross_traffic_spec(config)
        if "rate" not in config:
            raise ValueError("cross_traffic requires rate")
        if "batch" in config:
            raise ValueError("cross_traffic cannot use packet-limited batch queues")
    if "rate" in config:
        unknown |= config["rate"].keys() ^ {"bits_per_second", "burst", "queue"}
    elif "batch" in config or config.get("steps"):
        raise ValueError("batch and steps need a rate")
    if "batch" in config:
        unknown |= config["batch"].keys() ^ {"count", "window"}
    for step in config.get("steps", ()):
        unknown |= step.keys() ^ {"at", "bits_per_second"}
    if unknown or ("jitter" in config) != (config.get("jitter_model") == "gaussian"):
        raise ValueError(f"unsupported impairment: {sorted(unknown) or 'jitter model'}")
    split(link)
    # With any rate, netem never lets a jittered packet overtake the last one. It
    # also releases the sending socket, so a full queue cannot push back on it.
    link.tc("add", "parent", "1:1", "handle", "2:", "netem", *delay({"delay": "0ms", **config}),
            "rate", LINE_RATE, "limit", LINE_LIMIT, "seed", seed)
    if "rate" in config:
        link.tc("add", "parent", "2:1", "handle", "3:",
                *bottleneck(config, config["rate"]["bits_per_second"], seed))


def step(link, config, bits_per_second, seed):
    """Change the bottleneck in place, keeping everything already queued."""
    link.tc("change", "parent", "2:1", "handle", "3:", *bottleneck(config, bits_per_second, seed))


def impair_packets(link, config, seed=None, step={}, before=(), after=()):
    """Install one direction's Voice profile or change it in place, with queries right before or after."""
    change = ("qdisc", "replace", "dev", link.interface, "parent", "1:1", "handle", "10:",
              *packet_queue({**config, **step}, step.get("bits_per_second"), seed))
    return link.batch(*before, change, *after)


def now():
    """Read the host's CLOCK_MONOTONIC in ms, the clock that adapters stamp their events with."""
    return time.monotonic_ns() / 1e6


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
        if match is None or match["time_ms"] > due + STEP_LATE_MS:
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
        check_schedule(f"{label}{suffix}", phase.get(schedule_key), phase.get(timestamp_key), STEP_LATE_MS)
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


def check_schedule(label, due_ms, actual_ms, limit_ms):
    """Keep the lower edge inclusive and the lateness limit exclusive."""
    delta = actual_ms - due_ms if all(type(v) in (float, int) for v in (due_ms, actual_ms)) else None
    if delta is None or not 0 <= delta < limit_ms:
        raise ValueError(f"{label} off schedule: field=time_ms expected={due_ms} actual={actual_ms} "
                         f"due_ms={due_ms} actual_ms={actual_ms} delta_ms={delta} limit_ms={limit_ms}")


def mismatch(field, expected, actual, reason):
    return ValueError(f"{reason}: field={field} expected={expected!r} actual={actual!r}")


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


Command = Sequence[str | Path]
# MoQ audio-quality's bind allowance also bounds the final drain.
BIND_MS = 20_000
# Binding followed by the same allowance to connect.
STARTUP_MS = 2 * BIND_MS


def protocol(transport):
    """L4 expected on the impaired media leg, irrespective of signaling."""
    if transport in {"quic", "webtransport", "webrtc-udp"}:
        return "udp"
    if transport in {"websocket", "websocket-tcp", "hls-tcp", "ll-hls-tcp"}:
        return "tcp"
    raise ValueError(f"unknown media transport {transport}")


def established(namespace=None):
    """Read SOCK_DIAG via iproute2. Keep both ports, including on IPv4-mapped sockets."""
    args = ["-N", namespace] if namespace else []
    rows = subprocess.check_output(["ss", *args, "-Hnt", "state", "established"], text=True)
    return {tuple(row.replace("[::ffff:", "").replace("]", "").split()[-2:]) for row in rows.splitlines()}


def packet_flow(packet):
    """Decode only the network and transport headers of one cooked IPv4 packet."""
    if len(packet) < 20:
        raise ValueError("truncated IPv4 header")
    header = (packet[0] & 15) * 4
    if packet[0] >> 4 != 4 or header < 20 or len(packet) < header + 8:
        raise ValueError("invalid IPv4 header")
    length, _, flags = struct.unpack_from("!HHH", packet, 2)
    if flags & 0x3fff:
        raise ValueError("fragmented media packet")
    if packet[9] == socket.IPPROTO_TCP:
        if len(packet) < header + 20:
            raise ValueError("truncated TCP header")
        offset = (packet[header + 12] >> 4) * 4
        if offset < 20 or length < header + offset:
            raise ValueError("invalid TCP header")
        if length == header + offset:
            return None  # A SYN, ACK or refused connection carries no stream data.
        proto = "tcp"
    elif packet[9] == socket.IPPROTO_UDP:
        size, = struct.unpack_from("!H", packet, header + 4)
        if size < 8 or size + header != length:
            raise ValueError("invalid UDP length")
        proto = "udp"
    elif packet[9] in {socket.IPPROTO_ICMP, socket.IPPROTO_IGMP}:
        return None  # port unreachable during teardown or multicast membership
    else:
        raise ValueError(f"unexpected IP protocol {packet[9]}")
    src, dst = struct.unpack_from("!HH", packet, header)
    return (proto, socket.inet_ntoa(packet[12:16]), src, socket.inet_ntoa(packet[16:20]), dst, length + ETHERNET)


def exclude_page_socket(tap, port):
    """Keep the two loopback copies of every raw Chromium frame out of the receive queue."""
    # Linux classic socket filter, linux/filter.h. The cooked tap starts at IPv4.
    # Any failed comparison accepts the packet for full validation by record().
    absolute_word, absolute_half, absolute_byte = 0x20, 0x28, 0x30
    equal, any_bits, ret = 0x15, 0x45, 0x06
    tests = [
        (absolute_word, 0xfffff008, socket.if_nametoindex("lo")),  # SKF_AD_IFINDEX
        (absolute_word, 0xfffff000, 0x0800),  # SKF_AD_PROTOCOL
        (absolute_byte, 0, 0x45),  # IPv4 without options
        (absolute_byte, 9, socket.IPPROTO_TCP),
        (absolute_word, 12, 0x7f000001),
        (absolute_word, 16, 0x7f000001),
    ]
    instructions = []
    for op, offset, expected in tests:
        instructions.append((op, 0, 0, offset))
        instructions.append((equal, 0, 2 * len(tests) + 6 - len(instructions), expected))
    instructions.extend([
        (absolute_half, 0, 0, 6), (any_bits, 5, 0, 0x3fff),  # fragments must fail validation
        (absolute_half, 0, 0, 20), (equal, 2, 0, port),
        (absolute_half, 0, 0, 22), (equal, 0, 1, port),
        (ret, 0, 0, 0), (ret, 0, 0, 120),
    ])
    code = ctypes.create_string_buffer(b"".join(struct.pack("=HBBI", *row) for row in instructions))
    tap.setsockopt(socket.SOL_SOCKET, 26, struct.pack("@HP", len(instructions), ctypes.addressof(code)))  # SO_ATTACH_FILTER


class FlowObserver:
    """Observe traffic in the impaired namespace only, after egress netem and on arrival.

    ETH_P_ALL sees outgoing packets as well as incoming ones. Do not bind to just
    the expected veth: off-interface traffic must be visible too. No payload is saved.
    """

    def __init__(self, link, namespace, transport, *, browser=False, report=False, proxy=False,
                 cross_traffic=False, cross_traffic_flows=None):
        self.link, self.namespace = link, namespace
        self.protocol = protocol(transport)
        self.controls = set()
        self.environment = {}
        # Dedicated in-namespace services, fixed by the runner, never by a manifest.
        if browser:
            self.controls.add(("tcp", 8000))
            self.environment["BENCH_PAGE_PORT"] = "8000"
        if report:
            self.controls.add(("udp", 4444))
            self.environment["BENCH_REPORT_PORT"] = "4444"
        if proxy:
            self.controls.add(("tcp", 7880))
        self.signaling = None
        self.rotating = False
        self.cross_traffic = cross_traffic
        if cross_traffic and (type(cross_traffic_flows) is not int or not 1 <= cross_traffic_flows <= MAX_CROSS_TRAFFIC_FLOWS):
            raise ValueError("cross_traffic_flows is required and must match the configured runner flows")
        self.cross_traffic_flows = cross_traffic_flows or 0
        self.flows = {}
        self.error = None

    def record(self, packet, address):
        interface, ethertype, kind = address[:3]
        if ethertype == 0x0806:  # ARP
            return
        if ethertype != 0x0800:
            raise ValueError(f"unexpected EtherType {ethertype:#x} on {interface}")
        flow = packet_flow(packet)
        if flow is None:
            return
        proto, src, sport, dst, dport, size = flow
        if interface != self.link:
            if (interface == "lo" and src == dst == "127.0.0.1"
                    and ((proto, sport) in self.controls or (proto, dport) in self.controls)):
                return
            raise ValueError(f"off-veth {proto} on {interface}: {src}:{sport} -> {dst}:{dport}")
        up = kind == socket.PACKET_OUTGOING
        if not up:
            src, sport, dst, dport = dst, dport, src, sport
        local, remote = f"{src}:{sport}", f"{dst}:{dport}"
        if self.cross_traffic and proto == "tcp" and (
                (dport == CROSS_TRAFFIC_PORT and CROSS_TRAFFIC_SOURCE_PORT <= sport < CROSS_TRAFFIC_SOURCE_PORT + self.cross_traffic_flows)
                or (sport == CROSS_TRAFFIC_PORT and CROSS_TRAFFIC_SOURCE_PORT <= dport < CROSS_TRAFFIC_SOURCE_PORT + self.cross_traffic_flows)):
            return
        if proto == "tcp" and (sport == CROSS_TRAFFIC_PORT or dport == CROSS_TRAFFIC_PORT):
            raise ValueError(f"unowned cross-traffic port {local} -> {remote}")
        if dst != PEER_IP or not (src == IMPAIRED_IP or self.rotating and src == REBOUND_IP):
            raise ValueError(f"unexpected {proto} veth route {local} to {remote}")
        if proto == "tcp" and remote == self.signaling:
            return  # Voice WebRTC's HTTP signaling shares the impaired path.
        if proto != self.protocol:
            raise mismatch("protocol", self.protocol, proto, "unexpected media protocol")
        pair = local, remote
        if pair not in self.flows:
            self.flows[pair] = dict(local=local, remote=remote, protocol=proto, interface=interface, up=0, down=0)
        seen = self.flows[pair]
        seen["up" if up else "down"] += size
        if proto == "tcp" and "established" not in seen:
            if pair in established() and (remote, local) in established(self.namespace):
                seen["established"] = True

    def read(self, tap, stop):
        try:
            while True:
                ready, _, _ = select.select([tap, stop], [], [])
                if tap not in ready:
                    return
                # Maximum IPv4 and TCP headers are each 60 bytes.
                self.record(*tap.recvfrom(120))
        except Exception as error:
            self.error = error

    @contextmanager
    def observe(self):
        with (socket.socket(socket.AF_PACKET, socket.SOCK_DGRAM, socket.htons(3)) as tap,
              ExitStack() as stack):
            if "BENCH_PAGE_PORT" in self.environment:
                exclude_page_socket(tap, int(self.environment["BENCH_PAGE_PORT"]))
            tap.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, int(Path("/proc/sys/net/core/rmem_max").read_text()))
            stop, wake = socket.socketpair()
            stack.callback(stop.close)
            stack.callback(wake.close)
            worker = threading.Thread(target=self.read, args=(tap, stop))
            worker.start()
            try:
                yield
            finally:
                wake.close()
                worker.join()
            if self.error:
                raise self.error
            # linux/if_packet.h SOL_PACKET, PACKET_STATISTICS, struct tpacket_stats
            _, dropped = struct.unpack("=II", tap.getsockopt(263, 6, 8))
            if dropped:
                raise ValueError(f"lost {dropped} packets from flow observer")

    def evidence(self):
        return list(self.flows.values())


def media_flows(flows, transport, interface, *, rebind=False, restart=False):
    """Recheck recorded flows at capture, resume and publication. Ignore unanswered probes."""
    if not isinstance(flows, list) or not flows:
        raise ValueError("missing kernel media flows")
    paths = []
    unique = set()
    for flow in flows:
        if not isinstance(flow, dict) or flow.get("protocol") != protocol(transport) or flow.get("interface") != interface:
            raise ValueError(f"wrong media protocol or interface: {flow}")
        for key, ips in (("local", (IMPAIRED_IP, REBOUND_IP) if rebind else (IMPAIRED_IP,)), ("remote", (PEER_IP,))):
            ip, _, port = str(flow.get(key)).partition(":")
            if ip not in ips or not re.fullmatch("[1-9][0-9]{0,4}", port) or int(port) > 65535:
                raise ValueError(f"invalid veth {key} endpoint: {flow}")
        reject_cross_traffic_port(flow["local"], "media local endpoint")
        reject_cross_traffic_port(flow["remote"], "media remote endpoint")
        pair = flow["local"], flow["remote"]
        if pair in unique or any(type(flow.get(way)) is not int or flow[way] < 0 for way in ("up", "down")):
            raise ValueError(f"invalid kernel flow: {flow}")
        unique.add(pair)
        if flow["up"] and flow["down"]:
            if flow["protocol"] == "tcp" and flow.get("established") is not True:
                raise ValueError(f"TCP tuple not established in both namespaces: {pair}")
            paths.append(flow)
    if not paths or not paths[0]["local"].startswith(IMPAIRED_IP + ":"):
        raise ValueError("no initial bidirectional impaired media flow")
    if not restart and any(flow["remote"] != paths[0]["remote"] for flow in flows):
        raise ValueError("traffic outside the media endpoint")
    return paths


def primary_flow(paths, direction):
    """A parallel QUIC dial can exchange handshakes without carrying the media."""
    largest = max(path[direction] for path in paths)
    selected = [path for path in paths if path[direction] == largest]
    if len(selected) != 1:
        raise ValueError("ambiguous media flow")
    return selected[0]


def flow_pair(flow):
    return {key: flow[key] for key in ("local", "remote")}


def check_pair(observed, pair):
    """A stack may know only its dial target. Every address it supplies must match."""
    if not isinstance(observed, dict) or observed.get("remote") != pair["remote"] or observed.get("local", pair["local"]) != pair["local"]:
        raise mismatch("hop", pair, observed, "stack and kernel disagree on the media hop")


# Roles cannot change the supervisor's routes or queues, inject packets or join its other namespace.
ROLE = ("setpriv", "--bounding-set=-net_admin,-net_raw,-sys_admin", "--")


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
