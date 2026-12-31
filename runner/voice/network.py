"""Run one pair of voice endpoints inside an unprivileged Linux user namespace."""

import json
import sys
import tomllib
from pathlib import Path

from grader.voice.recovery import FIRST_EPOCH
from .. import netns, flows as flows_mod, cross_traffic, wire as wire_mod
from ..common import DEVICE
from ..netns import now
from .contract import read_json
from .matrix import VOICE_ROWS

CALLER = "veth-c"
AGENT = "veth-a"
LINKS = {"up": netns.Link(CALLER), "down": netns.Link(AGENT, "agent")}
REMOTE = netns.PEER_IP
IN_AGENT = ["ip", "netns", "exec", "agent"]


def setup():
    supervisor = wire_mod.PhaseSupervisor(LINKS)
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
    return netns.netem_qdisc(queues)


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
    return netns.qdisc_counters(LINKS[direction])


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
    return held


def wire():
    return wire_mod.interface_wire(CALLER)


WireSeries = wire_mod.WireSeries


def _anchor_time(work, anchor_name, started, offsets):
    """Use an endpoint's media event as the impairment clock origin.

    Adapters must report an explicit monotonic timestamp for anchored profiles.
    Profiles without an anchor use the first observed media byte instead.
    """
    return wire_mod.read_event_anchor(work, anchor_name, started, offsets)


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
    row = VOICE_ROWS[adapter]
    observer = supervisor.observer(row.transport, browser="chromium" in row.caller_components)
    with observer.observe(), supervisor.peer(agent_command, announce=True, env=environments["agent"]) as agent:
        # Use MoQ audio-quality's 20 s bind allowance.
        target = wire_mod.read_ready(agent, bind, wire_mod.BIND_MS)
        if row.transport == "webrtc-udp":
            observer.signaling = target if row.topology == "p2p" else f"{REMOTE}:7880"
        for way, link in LINKS.items():
            netns.impair_packets(link, profile[way], profile["seed"])
        offsets = {}
        phase_evidence = []
        times = [netns.duration(step["at"]) * 1000 for step in steps]
        key = f"{direction}_bytes"
        # The native caller can exit while its last buffer drains through the reference speaker.
        drain_ms = DEVICE["audio_output_ms"] if row.presentation == "runner" else 0
        with WireSeries(runner_dir / "wire_bytes_series.jsonl", wire, drain_ms=drain_ms) as series:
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
                    observer.rotating = True
                    transition["addresses"] = rotate(agent_mac)
                    transition["rebound_ms"] = wire()["timestamp_ms"]
                phase_evidence.append(transition)
                return True

            anchor, phase, caller_pid = supervisor.run(
                agent, command("caller", netns.IMPAIRED_IP, target), env=environments["caller"] | observer.environment,
                read_anchor=read_anchor,
                phases=len(steps), scheduled=scheduled, apply=apply, sample=lambda _: series.check(),
                caller_budget_ms=max(times, default=0) + wire_mod.STARTUP_MS)
        series.check()
        final = series.row
        if anchor_name and anchor is None:
            raise ValueError(f"missing required Voice {anchor_name} event")
        if phase != len(steps) or final[f"{direction}_bytes"] <= initial:
            raise ValueError(f"missing live traffic across netem phases: phase={phase}/{len(steps)} bytes={final[f'{direction}_bytes']}/{initial}")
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
    flows = observer.evidence()
    rotated = any(entry["rebind"] for entry in phase_evidence)
    paths = flows_mod.media_flows(flows, row.transport, CALLER, rebind=rotated, restart=rotated and row.topology == "p2p")
    if paths[0]["remote"] != target:
        raise ValueError("initial media flow missed the announced agent socket")
    rebinds = int(any(path["local"].startswith(netns.REBOUND_IP + ":") for path in paths))
    if rotated and epoch < 4 and not rebinds:
        raise ValueError("missing live rebind transition")
    report = {"backend": "linux-netem", "verify": True, "exit_code": 0,
              "pids": {"caller": caller_pid, "agent": agent.pid},
              "seed": profile["seed"], "profile": scenario, "target": target, "endpoint": target,
              "anchor": anchor_name, "phase_evidence": phase_evidence,
              "flows": flows, "rebinds": rebinds, "raw": raw,
              "rebind_mode": "veth-address-rotation" if rotated else None,
              "veth": {key: final[key] for key in ("up_bytes", "down_bytes")}}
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
    if rotated:
        rebind = next(item for item in phase_evidence if item["rebind"])
        report.update(anchor_ms=anchor, rebind_ms=rebind["rebound_ms"] - anchor)
        if epoch >= 4:
            caller = read_json(work / "caller/caller.json", "caller manifest")
            detected = caller["rebind_detected_monotonic_ms"]
            if detected is not None and not wire_mod.on_clock(detected, anchor):
                raise ValueError("invalid caller disconnect timestamp")
            report.update(rebind_verified=True, rebind_detected_ms=None if detected is None else detected - anchor)
    (runner_dir / "backend.json").write_text(json.dumps(report))


if __name__ == "__main__":
    with sys.stdin:
        config = json.load(sys.stdin)
    for key in ("work", "runner_dir"):
        config[key] = Path(config[key])
    run(**config)
