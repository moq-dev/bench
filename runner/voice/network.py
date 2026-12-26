"""Run one pair of voice endpoints inside an unprivileged Linux user namespace."""

import json
import re
import select
import subprocess
import sys
import time
import threading
import tomllib
from pathlib import Path

from .. import netns
from ..netns import now
from .matrix import POLICY, TTS_SPEED, scenario_policy

CALLER = "veth-c"
AGENT = "veth-a"
LINKS = {"up": netns.Link(CALLER), "down": netns.Link(AGENT, "agent")}
REMOTE = netns.PEER_IP
IN_AGENT = ["ip", "netns", "exec", "agent"]


def setup():
    supervisor = netns.PhaseSupervisor(LINKS)
    for link in LINKS.values():
        netns.split(link)
    # Counts each wire packet before netem, so a blackout cannot hide what it drops.
    LINKS["down"].batch(("qdisc", "add", "dev", AGENT, "clsact"),
                        ("filter", "add", "dev", AGENT, "egress", "matchall", "action", "pass"))
    return supervisor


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
    return {"timestamp_ms": now(),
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
            if not netns.on_clock(stamp, started):
                # Another clock would silently move the impairment off its target.
                raise ValueError(f"{event['event']} is not on the capture's monotonic clock")
            return stamp
    return None


def run(executable, adapter, latency, source, work, min_latency="0"):
    supervisor = setup()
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
    with supervisor.peer(command("agent", bind, f"{bind}:0"), announce=True) as agent:
        # Use MoQ audio-quality's 20 s bind allowance.
        deadline = now() + netns.BIND_MS
        line = bytearray()
        while len(line) <= len('{"ready": "10.231.0.2:65535"}'):
            if not select.select([agent.stdout], [], [], max(0, deadline - now()) / 1000)[0]:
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
        for way, link in LINKS.items():
            netns.impair_packets(link, profile[way], profile["seed"])
        phase_evidence = []
        offsets = [netns.duration(step["at"]) * 1000 for step in steps]
        key = f"{direction}_bytes"
        with WireSeries(work / "wire_bytes_series.jsonl") as series:
            initial = count = series.row[key]

            def sample():
                nonlocal count
                series.check()
                count = wire()[key]

            def read_anchor(started):
                event = _anchor_time(work, anchor_name, started)
                if event is not None:
                    return event
                if not anchor_name and count > initial:
                    return now()
                return None

            def scheduled(phase, anchor):
                # Start recovery from the actual loss edge so a late step never shortens the blackout.
                if phase and steps[phase].get("loss") == 0.0 and phase_evidence[-1]["loss"] == 1.0:
                    return phase_evidence[-1]["timestamp_ms"] + policy["blackout_ms"]
                return anchor + offsets[phase]

            def apply(phase, due):
                step = steps[phase]
                previous = phase_evidence[-1]["counter"] if phase else initial
                if count <= previous and step.get("loss", 0) != 0.0:
                    return False
                transition = {
                    "phase": phase,
                    "at_s": netns.duration(step["at"]),
                    "counter": count,
                    "scheduled_ms": due,
                    # tc applied the change between these two stamps.
                    "requested_ms": now(),
                    "rebind": bool(step.get("rebind", False)),
                    "loss": step.get("loss", 0.0),
                }
                change = LINKS[direction], profile[direction], profile["seed"], step
                if policy["kind"] != "downlink-blackout":
                    netns.impair_packets(*change)
                # Count outside the blackout's edges, so it never claims a packet it missed.
                elif step["loss"]:
                    transition.update(offered(*netns.impair_packets(*change, after=OFFERED)[:2]))
                else:
                    transition["delivered"] = delivered()
                    transition.update(offered(*netns.impair_packets(*change, before=OFFERED)[:2]))
                transition["timestamp_ms"] = wire()["timestamp_ms"]
                if step.get("rebind"):
                    rotate()
                    transition["rebound_ms"] = wire()["timestamp_ms"]
                phase_evidence.append(transition)
                return True

            anchor, phase = supervisor.run(
                agent, command("caller", netns.IMPAIRED_IP, target), read_anchor=read_anchor,
                phases=len(steps), scheduled=scheduled, apply=apply, sample=sample,
                caller_budget_ms=max(offsets, default=0) + netns.STARTUP_MS)
        series.check()
        row = series.row
        if anchor_name and anchor is None:
            raise ValueError(f"missing required Voice {anchor_name} event")
        if phase != len(steps) or row[key] <= initial:
            raise ValueError(f"missing live traffic across netem phases: phase={phase}/{len(steps)} bytes={row[key]}/{initial}")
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
    rebinds = sum(step["rebind"] for step in phase_evidence)
    rebind_mode = "veth-address-rotation" if rebinds else None
    if rebinds:
        agent_data = json.loads((work / "agent.json").read_text())
        peers = [address.rpartition(":")[0] for address in agent_data.get("peer_history", [])]
        if not peers or peers[0] != netns.IMPAIRED_IP or netns.REBOUND_IP not in peers[1:]:
            raise ValueError("agent did not observe caller source-IP migration")
        rebinds = sum(left != right for left, right in zip(peers, peers[1:]))
    report = {"backend": "linux-netem", "verify": True, "exit_code": 0,
              "seed": profile["seed"], "profile": scenario, "target": target, "endpoint": target,
              "anchor": anchor_name, "phase_evidence": phase_evidence,
              "rebinds": rebinds, "rebind_mode": rebind_mode, "raw": raw,
              "veth": {key: row[key] for key in ("up_bytes", "down_bytes")}}
    if policy["kind"] == "downlink-blackout":
        lost, restored = phase_evidence
        rows = [json.loads(line) for line in (work / "wire_bytes_series.jsonl").read_text().splitlines()]
        # The link delays every reply byte, so what arrived by the anchor came before the reply.
        start = max((item["down_bytes"] for item in rows if item["timestamp_ms"] <= anchor), default=0)
        report["blackout"] = {
            "reply_start_delivered": {"bytes": start}, "loss_start_offered": lost["offered"],
            "loss_end_offered": restored["offered"], "loss_end_delivered": restored["delivered"],
            "end_delivered": delivered(), "drops": restored["drops"] - lost["drops"],
        }
    if rebinds:
        rebind = next(item for item in phase_evidence if item["rebind"])
        report["rebind_ms"] = rebind["rebound_ms"] - anchor
    (work / "backend.json").write_text(json.dumps(report))


if __name__ == "__main__":
    run(*sys.argv[1:5], Path(sys.argv[5]), *(sys.argv[6:7]))
