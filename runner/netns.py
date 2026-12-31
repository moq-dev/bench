"""Unprivileged Linux namespace pair joined by one veth, with tc netem impairment."""

import json
import math
import platform
import re
import subprocess
import time
from dataclasses import dataclass
from functools import cached_property
from pathlib import Path

# The private PID namespace reaps every process in the tree with its first one.
UNSHARE = ("unshare", "-Urmn", "--pid", "--fork", "--kill-child")
IMPAIRED_IP = "10.231.0.1"
PEER_IP = "10.231.0.2"
REBOUND_IP = "10.231.0.3"
# Keep this listener outside Linux's normal ephemeral range on the existing
# veth addresses so the runner can prove that competing flow uses the media
# bottleneck without changing ICE candidate sets.
CROSS_TRAFFIC_PORT = 19231
CROSS_TRAFFIC_SOURCE_PORT = CROSS_TRAFFIC_PORT + 1
MAX_CROSS_TRAFFIC_FLOWS = 64
DEFAULT_MIN_PEAK_BACKLOG_RATIO = 0.8
ETHERNET = 14
FRAME = 1500 + ETHERNET
PACKET = 1200
LINE_RATE = "100gbit"
LINE_LIMIT = 100_000
# Coarse, because the host monitor already voids a supervisor that waited for the CPU.
STEP_LATE_MS = 1000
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
def check_schedule(label, due_ms, actual_ms, limit_ms):
    """Keep the lower edge inclusive and the lateness limit exclusive."""
    delta = actual_ms - due_ms if all(type(v) in (float, int) for v in (due_ms, actual_ms)) else None
    if delta is None or not 0 <= delta < limit_ms:
        raise ValueError(f"{label} off schedule: field=time_ms expected={due_ms} actual={actual_ms} "
                         f"due_ms={due_ms} actual_ms={actual_ms} delta_ms={delta} limit_ms={limit_ms}")
def mismatch(field, expected, actual, reason):
    return ValueError(f"{reason}: field={field} expected={expected!r} actual={actual!r}")
# Roles cannot change the supervisor's routes or queues, inject packets or join its other namespace.
ROLE = ("setpriv", "--bounding-set=-net_admin,-net_raw,-sys_admin", "--")

