"""Run one pair of voice endpoints inside an unprivileged Linux user namespace."""

import json
import platform
import re
import select
import subprocess
import sys
import time
import threading
import tomllib
from contextlib import contextmanager
from pathlib import Path

from .matrix import POLICY, scenario_policy

CALLER = "veth-c"
AGENT = "veth-a"
REMOTE = "10.231.0.2"
IN_AGENT = ["ip", "netns", "exec", "agent"]


def setup():
    # unshare already created the caller namespace. The private mount keeps the
    # agent name local to this run, and sysfs must see the new caller netns.
    subprocess.run(["sh", "-ec", """
        mount --make-rprivate /
        mkdir -p /run/netns
        mount -t tmpfs tmpfs /run/netns
        ip netns add agent
        ip link add veth-c type veth peer name veth-a netns agent
        # netem counts queue entries, so an offloaded batch would occupy one
        # slot and share one loss draw. TCP honors gso_max_segs. UDP_SEGMENT
        # ignores it, so tbf splits any entry above its burst, one Ethernet
        # frame, at a rate far beyond every profile. tbf alone is not enough: it
        # reports a fully lost TCP batch as a local drop, not as wire loss.
        ip link set veth-c gso_max_segs 1
        ip -n agent link set veth-a gso_max_segs 1
        frame="root handle 1: tbf rate 10gbit burst 1514 latency 1s"
        tc qdisc add dev veth-c $frame
        tc -n agent qdisc add dev veth-a $frame
        ip addr add 10.231.0.1/29 dev veth-c
        ip -n agent addr add 10.231.0.2/29 dev veth-a
        ip link set lo up
        ip -n agent link set lo up
        ip link set veth-c up
        ip -n agent link set veth-a up
        mount -t sysfs sysfs /sys
    """], check=True)


def check_netem_seed_support():
    """Require versions that implement the tc netem seed option."""
    try:
        version = subprocess.check_output(["tc", "-V"], text=True, stderr=subprocess.STDOUT)
    except (FileNotFoundError, subprocess.CalledProcessError) as error:
        raise RuntimeError("Voice netem requires iproute2 tc >= 6.7") from error
    iproute = re.search(r"iproute2-(\d+)\.(\d+)", version)
    kernel = re.match(r"(\d+)\.(\d+)", platform.release())
    if not iproute or not kernel or (int(iproute[1]), int(iproute[2])) < (6, 7) or (int(kernel[1]), int(kernel[2])) < (6, 7):
        raise RuntimeError("Voice netem seed requires Linux kernel >= 6.7 and iproute2 >= 6.7")


def _duration(value):
    if not isinstance(value, str):
        raise ValueError("netem duration must be a string")
    if value.endswith("ms"):
        return float(value[:-2]) / 1000
    if value.endswith("s"):
        return float(value[:-1])
    raise ValueError(f"unsupported netem duration: {value}")


def qdisc(direction, config, rate=None, seed=None):
    interface = CALLER if direction == "up" else AGENT
    command = ["tc"] if direction == "up" else ["tc", "-n", "agent"]
    command += ["qdisc", "replace", "dev", interface, "parent", "1:1", "handle", "10:", "netem", "delay", config["delay"]]
    if config.get("jitter") is not None:
        command += [config["jitter"]]
        model = config.get("jitter_model", "normal")
        model = {"gaussian": "normal"}.get(model, model)
        if model not in {"uniform", "normal", "pareto", "paretonormal"}:
            raise ValueError(f"unsupported netem jitter model: {model}")
        command += ["distribution", model]
    rate_config = config.get("rate", {})
    if rate_config:
        if not isinstance(rate_config, dict) or not isinstance(rate_config.get("queue"), str):
            raise ValueError("netem rate.queue must be a duration")
        rate = rate or rate_config.get("bits_per_second")
        if not isinstance(rate, int) or rate <= 0:
            raise ValueError("netem rate.bits_per_second must be positive")
        queue_packets = max(1, round(rate * _duration(rate_config["queue"]) / 8 / 1200))
        burst = rate_config.get("burst")
        if type(burst) is not int or burst <= 0:
            raise ValueError("netem rate.burst must be a positive byte count")
        # tc netem has no token-bucket burst option. Its packet limit is the
        # closest supported equivalent, and retaining the burst-sized floor
        # prevents a profile from silently losing that bound.
        command += ["limit", str(max(queue_packets, (burst + 1199) // 1200))]
    if rate:
        command += ["rate", f"{rate}bit"]
    batch = config.get("batch")
    if batch:
        if type(batch) is not dict or type(batch.get("count")) is not int or batch["count"] <= 0:
            raise ValueError("netem batch.count must be a positive integer")
        command += ["slot", batch["window"], batch["window"], "packets", str(batch["count"])]
    loss = config.get("loss", 0)
    if type(loss) not in (int, float) or not 0 <= loss <= 1:
        raise ValueError("netem loss must be a probability between zero and one")
    if loss:
        command += ["loss", f"{loss * 100:g}%"]
    if seed is not None:
        command += ["seed", str(seed)]
    subprocess.run(command, check=True)


def counters(direction):
    interface = CALLER if direction == "up" else AGENT
    namespace = [] if direction == "up" else ["-n", "agent"]
    link, = json.loads(subprocess.check_output(["ip", *namespace, "-j", "-s", "link", "show", "dev", interface]))
    queues = json.loads(subprocess.check_output(["tc", *namespace, "-j", "-s", "qdisc", "show", "dev", interface]))
    queue, = [item for item in queues if item["kind"] == "netem"]
    return {"tx_bytes": link["stats64"]["tx"]["bytes"], "qdisc": queue}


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
def process(command, **kwargs):
    with subprocess.Popen(command, **kwargs) as child:
        try:
            yield child
        finally:
            if child.poll() is None:
                child.kill()


@contextmanager
def route(target, profile):
    """Apply the same two-netns netem path to every Voice transport."""
    for direction in ("up", "down"):
        config = profile[direction]
        qdisc(direction, config, config.get("rate", {}).get("bits_per_second"), profile["seed"])
    yield target


def check_exit(child):
    if child.poll() not in (0, None):
        raise subprocess.CalledProcessError(child.returncode, child.args)


def run(executable, adapter, latency, source, work):
    check_netem_seed_support()
    setup()
    profile = tomllib.loads((work / "profile.toml").read_text())
    scenario = profile["name"]
    policy = scenario_policy(scenario)
    direction = policy["direction"]
    anchor_name = policy.get("anchor")
    steps = profile[direction].get("steps", [])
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
                                    # tc applied the change between these two stamps.
                                    "requested_ms": time.monotonic_ns() / 1e6,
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
    if rebinds:
        rebind = next(item for item in phase_evidence if item["rebind"])
        report["rebind_ms"] = rebind["timestamp_ms"] - anchor * 1000
    (work / "backend.json").write_text(json.dumps(report))


if __name__ == "__main__":
    run(*sys.argv[1:5], Path(sys.argv[5]))
