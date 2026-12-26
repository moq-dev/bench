"""Unprivileged Linux namespace pair joined by one veth, with tc netem impairment."""

import json
import os
import platform
import re
import signal
import subprocess
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass
from functools import cached_property, wraps

# The private PID namespace reaps every process in the tree with its first one.
UNSHARE = ("unshare", "-Urmn", "--pid", "--fork", "--kill-child")
IMPAIRED_IP = "10.231.0.1"
PEER_IP = "10.231.0.2"
REBOUND_IP = "10.231.0.3"
ETHERNET = 14
FRAME = 1500 + ETHERNET
# Nominal datagram for the one limit netem counts in packets.
PACKET = 1200
# Far above every profile, so these stages only segment, order and delay.
LINE_RATE = "100gbit"
LINE_LIMIT = 100_000
# Coarse, because the host monitor already voids a supervisor that waited for the CPU.
STEP_LATE_MS = 1000

# The shell refuses to start a child after its runner has died.  The parent-death
# signal then covers the interval after that guard and the private namespace
# reaps the complete process tree.
ORPHAN_GUARD = '[ "$PPID" = "$0" ] || exit 1; exec "$@"'


def orphan_guard(command):
    """Prefix a command with parent-death reaping and the orphan guard."""
    return ("setpriv", "--pdeathsig", "KILL", "sh", "-c", ORPHAN_GUARD,
            str(os.getpid()), *command)


@contextmanager
def hold_interrupts():
    """Deliver SIGINT and SIGTERM after a critical child spawn has completed.

    Python only permits installing signal handlers from the main thread.  Live
    captures are also launched from worker pools, where there is no handler to
    mask and the context is therefore intentionally a no-op.
    """
    if threading.current_thread() is not threading.main_thread():
        yield
        return
    held = []

    def hold(signum, _frame):
        held.append(signum)

    previous = {signum: signal.signal(signum, hold) for signum in (signal.SIGINT, signal.SIGTERM)}
    try:
        yield
    finally:
        for signum, handler in previous.items():
            signal.signal(signum, handler)
        if held:
            signal.raise_signal(held[0])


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

    def counters(self):
        """Read the raw interface and queue counters, outermost queue first."""
        link = self.ip(f"link show dev {self.interface}")
        queues, = self.batch()
        return dict(link=link, qdiscs=queues)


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
    unknown = config.keys() - {"delay", "jitter", "jitter_model", "loss", "rate", "batch", "steps"}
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
    if topology in ("relay", "sfu"):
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
