"""Run one pair of voice endpoints inside an unprivileged Linux user namespace."""

import json
import re
import select
import subprocess
import sys
import time
import threading
import tomllib
from contextlib import contextmanager
from pathlib import Path

from .. import netns
from ..netns import check_exit, process
from .matrix import POLICY, TTS_SPEED, scenario_policy

CALLER = "veth-c"
AGENT = "veth-a"
LINKS = {"up": netns.Link(CALLER), "down": netns.Link(AGENT, "agent")}
REMOTE = netns.PEER_IP
IN_AGENT = ["ip", "netns", "exec", "agent"]


def setup():
    netns.setup("agent", CALLER, AGENT)
    for link in LINKS.values():
        netns.split(link)
    # Counts each wire packet before netem, so a blackout cannot hide what it drops.
    LINKS["down"].batch(("qdisc", "add", "dev", AGENT, "clsact"),
                        ("filter", "add", "dev", AGENT, "egress", "matchall", "action", "pass"))


# What the agent has offered to its impaired queue, dropped packets included, and the queue itself.
OFFERED = (("filter", "show", "dev", AGENT, "egress"), ("qdisc", "show", "dev", AGENT))


def offered(filters, queues):
    """Read the counters around a downlink blackout's edge."""
    action, = [action for item in filters for action in item.get("options", {}).get("actions", [])]
    return {"offered": {key: action["stats"][key] for key in ("bytes", "packets")}, "drops": netem(queues)["drops"]}


def netem(queues):
    """Pick the impaired queue out of an interface's."""
    queue, = [item for item in queues if item["kind"] == "netem"]
    return queue


def qdisc(direction, config, rate=None, seed=None, before=(), after=()):
    """Install or change one direction's queue, with queries right before or after it."""
    command = ["netem", *netns.delay(config)]
    rate_config = config.get("rate", {})
    if rate_config:
        if not isinstance(rate_config, dict) or not isinstance(rate_config.get("queue"), str):
            raise ValueError("netem rate.queue must be a duration")
        rate = rate or rate_config.get("bits_per_second")
        if not isinstance(rate, int) or rate <= 0:
            raise ValueError("netem rate.bits_per_second must be positive")
        queue_packets = max(1, round(rate * netns.duration(rate_config["queue"]) / 8 / netns.PACKET))
        burst = rate_config.get("burst")
        if type(burst) is not int or burst <= 0:
            raise ValueError("netem rate.burst must be a positive byte count")
        # tc netem has no token-bucket burst option. Its packet limit is the
        # closest supported equivalent, and retaining the burst-sized floor
        # prevents a profile from silently losing that bound.
        command += ["limit", max(queue_packets, (burst + 1199) // 1200)]
    if rate:
        command += ["rate", f"{rate}bit"]
    if config.get("batch"):
        command += netns.slot(config["batch"])
    if seed is not None:
        command += ["seed", seed]
    link = LINKS[direction]
    change = ("qdisc", "replace", "dev", link.interface, "parent", "1:1", "handle", "10:", *command)
    return link.batch(*before, change, *after)


def counters(direction):
    raw = LINKS[direction].counters()
    return {"tx_bytes": raw["link"]["stats64"]["tx"]["bytes"], "qdisc": netem(raw["qdiscs"])}


def delivered():
    """Count what the link has handed to the caller."""
    stats = Path("/sys/class/net") / CALLER / "statistics"
    return {key: int((stats / f"rx_{key}").read_text()) for key in ("bytes", "packets")}


def rotate():
    """Rotate the caller's address, as a NAT would."""
    # Losing its last address also drops the caller's neighbors, and a new ARP
    # exchange would stall media in both impaired queues.
    subprocess.run(["sh", "-ec", """
        agent=$(ip netns exec agent cat /sys/class/net/"$2"/address)
        ip addr del "$3/29" dev "$1"
        ip addr add "$4/29" dev "$1"
        ip neigh replace "$5" lladdr "$agent" dev "$1" nud permanent
    """, "rebind", CALLER, AGENT, netns.IMPAIRED_IP, netns.REBOUND_IP, REMOTE], check=True)


def wire():
    stats = Path("/sys/class/net") / CALLER / "statistics"
    return {"timestamp_ms": time.monotonic_ns() / 1e6,
            "up_bytes": int((stats / "tx_bytes").read_text()),
            "down_bytes": int((stats / "rx_bytes").read_text())}


class WireSeries(threading.Thread):
    """Record cumulative media-interface counters every 10 ms.

    A dedicated thread on absolute deadlines keeps the cadence while the
    supervisor forks tc and ip.
    """

    PERIOD_S = 0.01

    def __init__(self, path):
        super().__init__(daemon=True)
        self.row = wire()
        self.error = None
        self._path = path
        self._done = threading.Event()

    def run(self):
        try:
            with self._path.open("x") as stream:
                print(json.dumps(self.row), file=stream)
                deadline = time.monotonic()
                while not self._done.is_set():
                    # Skip missed ticks instead of bunching late samples.
                    deadline = max(deadline + self.PERIOD_S, time.monotonic())
                    self._done.wait(deadline - time.monotonic())
                    row = wire()
                    if row["timestamp_ms"] <= self.row["timestamp_ms"] or any(row[key] < self.row[key] for key in row):
                        raise ValueError("wire counters regressed")
                    print(json.dumps(row), file=stream)
                    self.row = row
        except Exception as error:
            self.error = error

    def check(self):
        if self.error is not None:
            raise self.error

    def __enter__(self):
        self.start()
        return self

    def __exit__(self, *_):
        self._done.set()
        self.join()


def _anchor_time(work, anchor_name, started):
    """Use an endpoint's media event as the impairment clock origin.

    Adapters must report an explicit monotonic timestamp for anchored profiles.
    Profiles without an anchor use the first observed media byte instead.
    """
    event_names = {
        "utterance": {"utterance_started", "speech_started"},
        "first-audio": {"first_audio", "tts_first_audio"},
    }.get(anchor_name, {"utterance_started", "speech_started", "first_audio", "tts_first_audio"})
    roles = ("agent",) if anchor_name == "first-audio" else ("caller", "agent")
    for role in roles:
        path = work / f"{role}.events.jsonl"
        if not path.is_file():
            continue
        try:
            lines = path.read_text().splitlines()
        except OSError:
            continue
        for line in lines:
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                continue
            if event.get("event") not in event_names:
                continue
            stamp = event.get("monotonic_ms", event.get("timestamp_ms"))
            if type(stamp) not in (int, float) or not started <= stamp / 1000 <= time.monotonic():
                # Another clock would silently move the impairment off its target.
                raise ValueError(f"{event['event']} is not on the capture's monotonic clock")
            return stamp / 1000
    return None


@contextmanager
def route(target, profile):
    """Apply the same two-netns netem path to every Voice transport."""
    for direction in ("up", "down"):
        config = profile[direction]
        qdisc(direction, config, config.get("rate", {}).get("bits_per_second"), profile["seed"])
    yield target


def run(executable, adapter, latency, source, work, min_latency="0"):
    netns.check_support()
    setup()
    profile = tomllib.loads((work / "profile.toml").read_text())
    scenario = profile["name"]
    policy = scenario_policy(scenario)
    direction = policy["direction"]
    anchor_name = policy.get("anchor")
    steps = profile[direction].get("steps", [])
    control = work / "control"
    control.mkdir()
    args = [executable, "--adapter", adapter, "--scenario", scenario,
            "--min-latency-ms", str(min_latency), "--max-latency-ms", latency,
            "--input-dir", source, "--output-dir", work, "--control-dir", control,
            "--uplink-asset", POLICY["uplink_asset_id"], "--downlink-asset", POLICY["downlink_asset_id"],
            "--tts-speed", str(TTS_SPEED)]

    def command(role, ip, endpoint):
        return [*args, "--role", role, "--bind-ip", ip, "--impairment-endpoint", endpoint,
                "--manifest-out", work / f"{role}.json", "--events-out", work / f"{role}.events.jsonl"]

    # The agent always binds its veth address. This keeps UDP, TCP, QUIC, and
    # WebTransport on the same isolated L3 path with identical accounting.
    bind = REMOTE
    agent_command = [*IN_AGENT, *command("agent", bind, f"{bind}:0")]
    with process(agent_command, stdout=subprocess.PIPE, bufsize=0) as agent:
        # Use MoQ audio-quality's 20 s bind allowance.
        deadline = time.monotonic() + 20
        line = bytearray()
        while len(line) <= len('{"ready": "10.231.0.2:65535"}'):
            if not select.select([agent.stdout], [], [], max(0, deadline - time.monotonic()))[0]:
                raise TimeoutError("Voice agent did not bind")
            byte = agent.stdout.read(1)
            if byte == b"\n":
                break
            if not byte:
                raise ValueError("agent exited before binding")
            line.extend(byte)
        else:
            raise ValueError("oversized Voice agent announcement")
        target = json.loads(line)["ready"]
        if not re.fullmatch(rf"{re.escape(bind)}:[1-9][0-9]{{0,4}}", target) or int(target.split(":")[1]) > 65535:
            raise ValueError(f"agent failed to bind: {target}")
        # Keep draining after the ready line so verbose adapters cannot block
        # on the supervisor's stdout pipe.
        threading.Thread(target=agent.stdout.read, daemon=True).start()
        with route(target, profile) as endpoint:
            phase = 0
            rebinds = 0
            anchor = None
            phase_evidence = []
            drain_deadline = None
            rebind_mode = None
            started = time.monotonic()
            max_step = max((float(step["at"].removesuffix("s")) for step in steps), default=0.0)
            deadline = started + max(20.0, max_step + 40.0)
            with WireSeries(work / "wire_bytes_series.jsonl") as series:
                initial = last_phase_bytes = series.row[f"{direction}_bytes"]
                with process(command("caller", "10.231.0.1", endpoint)) as caller:
                    while True:
                        if time.monotonic() >= deadline:
                            raise TimeoutError("Voice capture exceeded its profile deadline")
                        check_exit(agent)
                        check_exit(caller)
                        series.check()
                        row = wire()
                        if caller.returncode == 0:
                            if phase < len(steps):
                                break
                            if agent.returncode == 0:
                                break
                            drain_deadline = drain_deadline or time.monotonic() + 20
                            if time.monotonic() >= drain_deadline:
                                raise TimeoutError("Voice agent did not drain after caller exit")
                        if anchor is None:
                            anchor = _anchor_time(work, anchor_name, started)
                            if anchor is None and not anchor_name and row[f"{direction}_bytes"] > initial:
                                anchor = time.monotonic()
                        if phase < len(steps):
                            step = steps[phase]
                            step_at = float(step["at"].removesuffix("s"))
                            if step.get("loss") == 0.0 and phase_evidence and phase_evidence[-1].get("loss") == 1.0:
                                step_at = (
                                    phase_evidence[-1]["timestamp_ms"] / 1000 - anchor
                                    + policy["blackout_ms"] / 1000
                                )
                            if anchor is not None and time.monotonic() - anchor >= step_at:
                                count = row[f"{direction}_bytes"]
                                if count <= last_phase_bytes and step.get("loss", 0) != 0.0:
                                    time.sleep(0.01)
                                    continue
                                transition = {
                                    "phase": phase,
                                    "at_s": float(step["at"].removesuffix("s")),
                                    "counter": count,
                                    "scheduled_ms": (anchor + step_at) * 1000,
                                    # tc applied the change between these two stamps.
                                    "requested_ms": time.monotonic_ns() / 1e6,
                                    "rebind": bool(step.get("rebind", False)),
                                    "loss": step.get("loss", 0.0),
                                }
                                config = {**profile[direction], **step}
                                change = direction, config, step.get("bits_per_second"), profile["seed"]
                                if policy["kind"] != "downlink-blackout":
                                    qdisc(*change)
                                # Count outside the blackout's edges, so it never claims a packet it missed.
                                elif step["loss"]:
                                    transition.update(offered(*qdisc(*change, after=OFFERED)[:2]))
                                else:
                                    transition["delivered"] = delivered()
                                    transition.update(offered(*qdisc(*change, before=OFFERED)[:2]))
                                transition["timestamp_ms"] = wire()["timestamp_ms"]
                                if step.get("rebind"):
                                    rotate()
                                    transition["rebound_ms"] = wire()["timestamp_ms"]
                                    rebind_mode = "veth-address-rotation"
                                    rebinds += 1
                                phase_evidence.append(transition)
                                last_phase_bytes = count
                                phase += 1
                        time.sleep(0.01)
                check_exit(agent)
            series.check()
            row = series.row
            if anchor_name and anchor is None:
                raise ValueError(f"missing required Voice {anchor_name} event")
            if phase != len(steps) or row[f"{direction}_bytes"] <= initial:
                raise ValueError(f"missing live traffic across netem phases: phase={phase}/{len(steps)} bytes={row[f'{direction}_bytes']}/{initial}")
            if policy["kind"] in {"uplink-blackout", "uplink-pareto", "downlink-blackout"}:
                restored = [
                    (left, right) for left, right in zip(phase_evidence, phase_evidence[1:])
                    if left.get("loss") == 1.0 and right.get("loss") == 0.0
                ]
                if not restored or any(
                    right["timestamp_ms"] - left["timestamp_ms"] < policy["blackout_ms"]
                    for left, right in restored
                ):
                    raise ValueError("netem blackout was shortened by scheduling delay")
    raw = {key: counters(key) for key in ("up", "down")}
    if rebinds:
        agent_data = json.loads((work / "agent.json").read_text())
        peers = [address.rpartition(":")[0] for address in agent_data.get("peer_history", [])]
        if not peers or peers[0] != "10.231.0.1" or "10.231.0.3" not in peers[1:]:
            raise ValueError("agent did not observe caller source-IP migration")
        rebinds = sum(left != right for left, right in zip(peers, peers[1:]))
    report = {"backend": "linux-netem", "verify": True, "exit_code": 0,
              "seed": profile["seed"], "profile": scenario, "target": target, "endpoint": endpoint,
              "anchor": anchor_name, "phase_evidence": phase_evidence,
              "rebinds": rebinds, "rebind_mode": rebind_mode, "raw": raw,
              "veth": {key: row[key] for key in ("up_bytes", "down_bytes")}}
    if policy["kind"] == "downlink-blackout":
        lost, restored = phase_evidence
        rows = [json.loads(line) for line in (work / "wire_bytes_series.jsonl").read_text().splitlines()]
        # The link delays every reply byte, so what arrived by the anchor came before the reply.
        start = max((item["down_bytes"] for item in rows if item["timestamp_ms"] <= anchor * 1000), default=0)
        report["blackout"] = {
            "reply_start_delivered": {"bytes": start}, "loss_start_offered": lost["offered"],
            "loss_end_offered": restored["offered"], "loss_end_delivered": restored["delivered"],
            "end_delivered": delivered(), "drops": restored["drops"] - lost["drops"],
        }
    if rebinds:
        rebind = next(item for item in phase_evidence if item["rebind"])
        report["rebind_ms"] = rebind["rebound_ms"] - anchor * 1000
    (work / "backend.json").write_text(json.dumps(report))


if __name__ == "__main__":
    run(*sys.argv[1:5], Path(sys.argv[5]), *(sys.argv[6:7]))
