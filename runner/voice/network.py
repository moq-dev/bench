"""Run one pair of voice endpoints inside an unprivileged Linux user namespace."""

import json
import re
import select
import sys
import time
import threading
import tomllib
from pathlib import Path

from grader.voice.recovery import FIRST_EPOCH
from .. import netns
from ..netns import now
from .contract import read_json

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
    LINKS["down"].count_egress()
    # Read back the permanent neighbor and warm the caller's ip batch pipe.
    return supervisor, LINKS["up"].ip(f"neigh show {REMOTE} dev {CALLER}")["lladdr"]


# What the agent has offered to its impaired queue, dropped packets included, and the queue itself.
OFFERED = (LINKS["down"].egress, ("qdisc", "show", "dev", AGENT))


def offered(filters, queues):
    """Read the counters around a downlink blackout's edge."""
    return {"offered": netns.offered(filters), "drops": netem(queues)["drops"]}


def netem(queues):
    """Pick the impaired queue out of an interface's."""
    queue, = [item for item in queues if item["kind"] == "netem"]
    return queue


def apply_step(profile, direction, phase, transition):
    """Read back both queues before starting the blackout clock. Only the primary link is shaped."""
    step = profile[direction]["steps"][phase]
    if "loss" not in step:
        netns.impair_packets(LINKS[direction], profile[direction], profile["seed"], step)
        return
    reverse = "up" if direction == "down" else "down"
    # Keep the whole measured loss interval inside the reverse outage, including the reply probes.
    ways = (reverse, direction) if step["loss"] else (direction, reverse)
    losses = {}
    for way in ways:
        change = LINKS[way], profile[way], profile["seed"], profile[way]["steps"][phase]
        if way == direction == "down":
            if step["loss"]:
                filters, queues, current = netns.impair_packets(*change, after=OFFERED)
            else:
                transition["delivered"] = delivered()
                filters, queues, current = netns.impair_packets(*change, before=OFFERED)
            transition.update(offered(filters, queues))
        else:
            current, = netns.impair_packets(*change)
        losses[way] = netem(current)["options"].get("loss-random", {}).get("loss", 0)
    transition["loss_by_direction"] = losses


def counters(direction):
    raw = LINKS[direction].counters()
    return {"tx_bytes": raw["link"]["stats64"]["tx"]["bytes"], "qdisc": netem(raw["qdiscs"])}


def delivered():
    """Count what the link has handed to the caller."""
    stats = Path("/sys/class/net") / CALLER / "statistics"
    return {key: int((stats / f"rx_{key}").read_text()) for key in ("bytes", "packets")}


def rotate(agent_mac):
    """Rotate the caller's address, as a NAT would."""
    # Losing its last address also drops the caller's neighbors, and a new ARP
    # exchange would stall media in both impaired queues.
    neighbor = LINKS["up"].ip(
        f"addr del {netns.IMPAIRED_IP}/29 dev {CALLER}",
        f"addr add {netns.REBOUND_IP}/29 dev {CALLER}",
        f"neigh replace {REMOTE} lladdr {agent_mac} dev {CALLER} nud permanent",
        f"neigh show {REMOTE} dev {CALLER}",
    )
    if neighbor["lladdr"] != agent_mac or "PERMANENT" not in neighbor["state"]:
        raise ValueError("failed to restore the agent neighbor after rebind")
    # The outage is only fair to grade if the old address is really gone.
    held = [each["local"] for each in LINKS["up"].ip(f"addr show dev {CALLER}")["addr_info"] if each["family"] == "inet"]
    if held != [netns.REBOUND_IP]:
        raise ValueError(f"the caller holds {held} after rebind")


def wire():
    stats = Path("/sys/class/net") / CALLER / "statistics"
    return {"timestamp_ms": now(),
            "up_bytes": int((stats / "tx_bytes").read_text()),
            "down_bytes": int((stats / "rx_bytes").read_text())}


class WireSeries(threading.Thread):
    """Record cumulative media-interface counters every 10 ms.

    A dedicated thread on absolute deadlines keeps the cadence while the
    supervisor changes the link.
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


def _anchor_time(work, anchor_name, started, offsets):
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
        path = work / role / f"{role}.events.jsonl"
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
                if not netns.on_clock(stamp, started):
                    # Another clock would silently move the impairment off its target.
                    raise ValueError(f"{event['event']} is not on the capture's monotonic clock")
                return stamp
    return None


def rebind_evidence(phases, anchor, peers, detected, epoch):
    """Say what the kernel and both endpoints saw of the caller's address change, in ms after the utterance began."""
    ips = [address.rpartition(":")[0] for address in peers]
    if not ips or ips[0] != netns.IMPAIRED_IP or epoch < FIRST_EPOCH and netns.REBOUND_IP not in ips[1:]:
        raise ValueError("agent did not observe caller source-IP migration")
    step, = [phase for phase in phases if phase["rebind"]]
    evidence = {"rebinds": sum(left != right for left, right in zip(ips, ips[1:])),
                "rebind_ms": step["rebound_ms"] - anchor}
    if epoch >= FIRST_EPOCH:
        # A stack may notice the change and still never move, so this does not depend on `rebinds`.
        evidence.update(anchor_ms=anchor, rebind_verified=True,
                        rebind_detected_ms=None if detected is None else detected - anchor)
    return evidence


def run(executable, adapter, latency, min_latency, work, control, audio, environments,
        runner_dir, profile_toml, policy, tts_speed, epoch=3, recovery_timeout_ms=None):
    supervisor, agent_mac = setup()
    profile = tomllib.loads(profile_toml)
    scenario = profile["name"]
    direction = policy["direction"]
    anchor_name = policy.get("anchor")
    steps = profile[direction].get("steps", [])
    mode = policy["kind"] if policy["kind"] in ("cold-connect", "aec") else "normal"

    def command(role, ip, endpoint):
        output = work / role
        return [executable, "--adapter", adapter, "--call-mode", mode,
                "--epoch", str(epoch),
                *(() if epoch < FIRST_EPOCH else ("--recovery-timeout-ms", str(recovery_timeout_ms))),
                "--min-latency-ms", str(min_latency), "--max-latency-ms", str(latency),
                *audio[role], "--output-dir", output, "--control-dir", control, "--tts-speed", str(tts_speed),
                "--role", role, "--bind-ip", ip, "--impairment-endpoint", endpoint,
                "--manifest-out", output / f"{role}.json", "--events-out", output / f"{role}.events.jsonl"]

    # The agent always binds its veth address. This keeps UDP, TCP, QUIC, and
    # WebTransport on the same isolated L3 path with identical accounting.
    bind = REMOTE
    agent_command = command("agent", bind, f"{bind}:0")
    with supervisor.peer(agent_command, announce=True, env=environments["agent"]) as agent:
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
        offsets = {}
        phase_evidence = []
        times = [netns.duration(step["at"]) * 1000 for step in steps]
        key = f"{direction}_bytes"
        with WireSeries(runner_dir / "wire_bytes_series.jsonl") as series:
            initial = series.row[key]

            def read_anchor(started):
                series.check()
                event = _anchor_time(work, anchor_name, started, offsets)
                if event is None and not anchor_name and wire()[key] > initial:
                    return now()
                return event

            def scheduled(phase, anchor):
                # A delayed start must never shorten the measured blackout.
                if phase and steps[phase].get("loss") == 0.0 and phase_evidence[-1]["loss"] == 1.0:
                    return phase_evidence[-1]["timestamp_ms"] + policy["blackout_ms"]
                return anchor + times[phase]

            def apply(phase, due):
                step = steps[phase]
                previous = phase_evidence[-1]["counter"] if phase else initial
                count = wire()[key]
                if count <= previous and step.get("loss", 0) != 0.0:
                    if now() >= due + netns.STEP_LATE_MS:
                        raise ValueError(f"idle link on {direction} held back blackout at {step['at']} "
                                         f"(bytes={count}, previous={previous})")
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
                apply_step(profile, direction, phase, transition)
                transition["timestamp_ms"] = wire()["timestamp_ms"]
                if step.get("rebind"):
                    rotate(agent_mac)
                    transition["rebound_ms"] = wire()["timestamp_ms"]
                phase_evidence.append(transition)
                return True

            anchor, phase, caller_pid = supervisor.run(
                agent, command("caller", netns.IMPAIRED_IP, target), env=environments["caller"], read_anchor=read_anchor,
                phases=len(steps), scheduled=scheduled, apply=apply, sample=lambda _: series.check(),
                caller_budget_ms=max(times, default=0) + netns.STARTUP_MS)
        series.check()
        row = series.row
        if anchor_name and anchor is None:
            raise ValueError(f"missing required Voice {anchor_name} event")
        if phase != len(steps) or row[f"{direction}_bytes"] <= initial:
            raise ValueError(f"missing live traffic across netem phases: phase={phase}/{len(steps)} bytes={row[f'{direction}_bytes']}/{initial}")
        if policy["kind"] in {"uplink-blackout", "downlink-blackout"}:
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
    rebind = {}
    if any(entry["rebind"] for entry in phase_evidence):
        observed = {role: read_json(work / f"{role}/{role}.json", f"{role} manifest") for role in ("caller", "agent")}
        rebind = rebind_evidence(phase_evidence, anchor, observed["agent"].get("peer_history", []),
                                 observed["caller"]["rebind_detected_monotonic_ms"] if epoch >= FIRST_EPOCH else None, epoch)
    report = {"backend": "linux-netem", "verify": True, "exit_code": 0,
              "pids": {"caller": caller_pid, "agent": agent.pid},
              "seed": profile["seed"], "profile": scenario, "target": target, "endpoint": target,
              "anchor": anchor_name, "phase_evidence": phase_evidence,
              "rebinds": 0, "rebind_mode": "veth-address-rotation" if rebind else None, "raw": raw,
              "veth": {key: row[key] for key in ("up_bytes", "down_bytes")},
              **rebind}
    if "start_offsets_ms" in policy:
        # Lets the verdict check the seed's offset against the policy.
        report["anchor_ms"] = anchor
    if policy["kind"] == "downlink-blackout":
        lost, restored = phase_evidence
        rows = [json.loads(line) for line in (runner_dir / "wire_bytes_series.jsonl").read_text().splitlines()]
        # The link delays every reply byte, so what arrived by the anchor came before the reply.
        start = max((item["down_bytes"] for item in rows if item["timestamp_ms"] <= anchor), default=0)
        report["blackout"] = {
            "reply_start_delivered": {"bytes": start}, "loss_start_offered": lost["offered"],
            "loss_end_offered": restored["offered"], "loss_end_delivered": restored["delivered"],
            "end_delivered": delivered(), "drops": restored["drops"] - lost["drops"],
        }
    (runner_dir / "backend.json").write_text(json.dumps(report))


if __name__ == "__main__":
    with sys.stdin:
        config = json.load(sys.stdin)
    for key in ("work", "runner_dir"):
        config[key] = Path(config[key])
    run(**config)
