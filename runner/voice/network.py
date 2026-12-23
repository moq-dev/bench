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
from .matrix import POLICY, scenario_policy

CALLER = "veth-c"
AGENT = "veth-a"
LINKS = {"up": netns.Link(CALLER), "down": netns.Link(AGENT, "agent")}
REMOTE = netns.PEER_IP
IN_AGENT = ["ip", "netns", "exec", "agent"]


def setup():
    netns.setup("agent", CALLER, AGENT)


def qdisc(direction, config, rate=None, seed=None):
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
    LINKS[direction].tc("replace", "root", *command)


def counters(direction):
    raw = LINKS[direction].counters()
    queue, = raw["qdiscs"]
    if queue["kind"] != "netem":
        raise ValueError("missing netem queue")
    return {"tx_bytes": raw["link"]["stats64"]["tx"]["bytes"], "qdisc": queue}


def wire():
    stats = Path("/sys/class/net") / CALLER / "statistics"
    return {"timestamp_ms": time.monotonic_ns() / 1e6,
            "up_bytes": int((stats / "tx_bytes").read_text()),
            "down_bytes": int((stats / "rx_bytes").read_text())}


def _anchor_time(work, anchor_name):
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
            if type(stamp) in (int, float):
                return float(stamp) / 1000
    return None


@contextmanager
def route(target, profile):
    """Apply the same two-netns netem path to every Voice transport."""
    for direction in ("up", "down"):
        config = profile[direction]
        qdisc(direction, config, config.get("rate", {}).get("bits_per_second"), profile["seed"])
    yield target


def run(executable, adapter, latency, source, work):
    netns.check_support()
    setup()
    profile = tomllib.loads((work / "profile.toml").read_text())
    scenario = profile["name"]
    policy = scenario_policy(scenario)
    direction = policy["direction"]
    anchor_name = policy.get("anchor")
    profile_steps = profile[direction].get("steps", [])
    steps = profile_steps
    control = work / "control"
    control.mkdir()
    args = [executable, "--adapter", adapter, "--scenario", scenario, "--max-latency-ms", latency,
            "--input-dir", source, "--output-dir", work, "--control-dir", control,
            "--uplink-asset", POLICY["uplink_asset_id"], "--downlink-asset", POLICY["downlink_asset_id"]]

    def command(role, ip, endpoint):
        return [*args, "--role", role, "--bind-ip", ip, "--impairment-endpoint", endpoint,
                "--manifest-out", work / f"{role}.json", "--events-out", work / f"{role}.events.jsonl"]

    # The agent always binds its veth address. This keeps UDP, TCP, QUIC, and
    # WebTransport on the same isolated L3 path with identical accounting.
    bind = REMOTE
    agent_command = [*IN_AGENT, *command("agent", bind, f"{bind}:0")]
    with process(agent_command, stdout=subprocess.PIPE, bufsize=0) as agent:
        # Use the same 20 s startup window as runner.transport.read_target.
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
        drain = threading.Thread(target=agent.stdout.read, daemon=True)
        drain.start()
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
            with (work / "wire_bytes_series.jsonl").open("x") as stream:
                previous = wire()
                initial = previous[f"{direction}_bytes"]
                last_phase_bytes = initial
                print(json.dumps(previous), file=stream)
                with process(command("caller", "10.231.0.1", endpoint)) as caller:
                    while True:
                        if time.monotonic() >= deadline:
                            raise TimeoutError("Voice capture exceeded its profile deadline")
                        check_exit(agent)
                        check_exit(caller)
                        row = wire()
                        if row["timestamp_ms"] <= previous["timestamp_ms"] or any(row[key] < previous[key] for key in row):
                            raise ValueError("wire counters regressed")
                        print(json.dumps(row), file=stream)
                        previous = row
                        if caller.returncode == 0:
                            if phase < len(steps):
                                break
                            if agent.returncode == 0:
                                break
                            drain_deadline = drain_deadline or time.monotonic() + 20
                            if time.monotonic() >= drain_deadline:
                                raise TimeoutError("Voice agent did not drain after caller exit")
                        if anchor is None:
                            anchor = _anchor_time(work, anchor_name)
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
                                    "timestamp_ms": row["timestamp_ms"],
                                    "rebind": bool(step.get("rebind", False)),
                                    "loss": step.get("loss", 0.0),
                                }
                                config = {**profile[direction], **step}
                                qdisc(direction, config, step.get("bits_per_second"), profile["seed"])
                                if step.get("rebind"):
                                    subprocess.run(["ip", "addr", "del", "10.231.0.1/29", "dev", CALLER], check=True)
                                    subprocess.run(["ip", "addr", "add", "10.231.0.3/29", "dev", CALLER], check=True)
                                    rebind_mode = "veth-address-rotation"
                                    rebinds += 1
                                transition["timestamp_ms"] = wire()["timestamp_ms"]
                                phase_evidence.append(transition)
                                last_phase_bytes = count
                                phase += 1
                        time.sleep(0.01)
                check_exit(agent)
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
    report = {"backend": "linux-netem", "seed": profile["seed"], "profile": scenario,
              "anchor": anchor_name, "phase_evidence": phase_evidence,
              "rebinds": rebinds, "rebind_mode": rebind_mode, "raw": raw}
    if rebinds:
        rebind = next(item for item in phase_evidence if item["rebind"])
        if anchor is None:
            raise ValueError("rebind transition has no utterance anchor")
        report["rebind_ms"] = rebind["timestamp_ms"] - anchor * 1000
    report.update(verify=True, exit_code=0, target=target, endpoint=endpoint,
                  phase_evidence=phase_evidence,
                  veth={key: row[key] for key in ("up_bytes", "down_bytes")})
    report["rebinds"] = rebinds
    (work / "backend.json").write_text(json.dumps(report))


if __name__ == "__main__":
    run(*sys.argv[1:5], Path(sys.argv[5]))
