"""Run one pair of voice endpoints inside an unprivileged Linux user namespace."""

import json
import re
import select
import subprocess
import sys
import time
import tomllib
from contextlib import contextmanager
from pathlib import Path

from .matrix import VOICE_ADAPTERS, scenario_policy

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
        ip addr add 10.231.0.1/29 dev veth-c
        ip -n agent addr add 10.231.0.2/29 dev veth-a
        ip link set lo up
        ip -n agent link set lo up
        ip link set veth-c up
        ip -n agent link set veth-a up
        mount -t sysfs sysfs /sys
    """], check=True)


def _duration(value):
    if not isinstance(value, str):
        raise ValueError("netem duration must be a string")
    if value.endswith("ms"):
        return float(value[:-2]) / 1000
    if value.endswith("s"):
        return float(value[:-1])
    raise ValueError(f"unsupported netem duration: {value}")


def _without_steps(text, direction):
    """Remove one dynamic step list while retaining all other TOML sections."""
    header = f"[[{direction}.steps]]"
    lines, skipping = [], False
    for line in text.splitlines():
        if line.strip() == header:
            skipping = True
            continue
        if skipping and line.lstrip().startswith("["):
            skipping = False
        if not skipping:
            lines.append(line)
    return "\n".join(lines) + "\n"


def qdisc(direction, config, rate=None):
    interface = CALLER if direction == "up" else AGENT
    command = ["tc"] if direction == "up" else ["tc", "-n", "agent"]
    command += ["qdisc", "replace", "dev", interface, "root", "netem", "delay", config["delay"]]
    if config.get("jitter") is not None:
        command += [config["jitter"]]
        model = config.get("jitter_model", "normal")
        model = {"gaussian": "normal"}.get(model, model)
        if model not in {"uniform", "normal", "pareto", "paretonormal"}:
            raise ValueError(f"unsupported netem jitter model: {model}")
        command += ["distribution", model]
    if rate:
        command += ["rate", f"{rate}bit"]
    rate_config = config.get("rate", {})
    if rate_config:
        if not isinstance(rate_config, dict) or not isinstance(rate_config.get("queue"), str):
            raise ValueError("netem rate.queue must be a duration")
        queue_packets = max(1, round(rate * _duration(rate_config["queue"]) / 8 / 1200))
        burst = rate_config.get("burst")
        if type(burst) is not int or burst <= 0:
            raise ValueError("netem rate.burst must be a positive byte count")
        # tc netem has no token-bucket burst option. Its packet limit is the
        # closest supported equivalent, and retaining the burst-sized floor
        # prevents a profile from silently losing that bound.
        command += ["limit", str(max(queue_packets, (burst + 1199) // 1200))]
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
    subprocess.run(command, check=True)


def counters(direction):
    interface = CALLER if direction == "up" else AGENT
    namespace = [] if direction == "up" else ["-n", "agent"]
    link, = json.loads(subprocess.check_output(["ip", *namespace, "-j", "-s", "link", "show", "dev", interface]))
    queue, = json.loads(subprocess.check_output(["tc", *namespace, "-j", "-s", "qdisc", "show", "dev", interface]))
    if queue["kind"] != "netem":
        raise ValueError("missing netem queue")
    return {"tx_bytes": link["stats64"]["tx"]["bytes"], "qdisc": queue}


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
    for role in ("caller", "agent"):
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
def process(command, **kwargs):
    with subprocess.Popen(command, **kwargs) as child:
        try:
            yield child
        finally:
            if child.poll() is None:
                child.kill()


@contextmanager
def route(target, work, profile, tcp, dynamic_direction=None):
    if tcp:
        for direction in ("up", "down"):
            config = profile[direction]
            qdisc(direction, config, config.get("rate", {}).get("bits_per_second"))
        yield target, None, None
        return
    shaper_profile = work / "shaper.toml"
    profile_text = (work / "profile.toml").read_text()
    if dynamic_direction:
        profile_text = _without_steps(profile_text, dynamic_direction)
        shaper_profile.write_text(profile_text)
    else:
        shaper_profile = work / "profile.toml"
    command = [*IN_AGENT, "moq-shaper", "--listen", f"{REMOTE}:0", "--target", target,
               "--profile", shaper_profile, "--report", work / "shaper.report.json"]
    with process(command, stdout=subprocess.PIPE, text=True) as shaper:
        shaper_start = time.monotonic()
        ready = shaper.stdout.readline().strip()
        suffix = f" -> {target}, seed {profile['seed']}, profile {profile['name']}"
        match = re.fullmatch(rf"shaper: ({re.escape(REMOTE)}:[0-9]+){re.escape(suffix)}", ready)
        if not match:
            raise ValueError(f"shaper failed to bind: {ready}")
        yield match[1], shaper, shaper_start
        shaper.terminate()
        if shaper.wait():
            raise subprocess.CalledProcessError(shaper.returncode, command)


def check_exit(child):
    if child.poll() not in (0, None):
        raise subprocess.CalledProcessError(child.returncode, child.args)


def run(executable, adapter, latency, source, work):
    setup()
    profile = tomllib.loads((work / "profile.toml").read_text())
    scenario = profile["name"]
    tcp = VOICE_ADAPTERS[adapter][0] == "websocket"
    policy = scenario_policy(scenario)
    direction = policy["direction"]
    anchor_name = policy.get("anchor")
    profile_steps = profile[direction].get("steps", [])
    native_rebind = not tcp and any(step.get("rebind", False) for step in profile_steps)
    dynamic_direction = direction if not tcp and profile_steps and not native_rebind else None
    steps = profile_steps if (tcp or dynamic_direction or native_rebind) else []
    bind = REMOTE if tcp else "127.0.0.1"
    control = work / "control"
    control.mkdir()
    args = [executable, "--adapter", adapter, "--scenario", scenario, "--max-latency-ms", latency,
            "--input-dir", source, "--output-dir", work, "--control-dir", control]

    def command(role, ip, endpoint):
        return [*args, "--role", role, "--bind-ip", ip, "--impairment-endpoint", endpoint,
                "--manifest-out", work / f"{role}.json", "--events-out", work / f"{role}.events.jsonl"]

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
        with route(target, work, profile, tcp, dynamic_direction) as (endpoint, shaper, shaper_start):
            phase = 0
            rebinds = 0
            anchor = None
            phase_evidence = []
            with (work / "wire_bytes_series.jsonl").open("x") as stream:
                previous = wire()
                initial = previous[f"{direction}_bytes"]
                last_phase_bytes = initial
                print(json.dumps(previous), file=stream)
                with process(command("caller", "10.231.0.1", endpoint)) as caller:
                    while True:
                        check_exit(agent)
                        check_exit(caller)
                        if shaper and shaper.poll() is not None:
                            raise ValueError("shaper exited during capture")
                        row = wire()
                        if row["timestamp_ms"] <= previous["timestamp_ms"] or any(row[key] < previous[key] for key in row):
                            raise ValueError("wire counters regressed")
                        print(json.dumps(row), file=stream)
                        previous = row
                        if caller.returncode == 0 and phase < len(steps):
                            break
                        if anchor is None:
                            anchor = _anchor_time(work, anchor_name)
                            if anchor is None and not anchor_name and row[f"{direction}_bytes"] > initial:
                                anchor = time.monotonic()
                        if caller.returncode == 0 and (agent.returncode == 0 or dynamic_direction) and phase == len(steps):
                            break
                        if phase < len(steps):
                            step = steps[phase]
                            if anchor is not None and time.monotonic() - anchor >= float(step["at"].removesuffix("s")):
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
                                }
                                if step.get("rebind"):
                                    if tcp:
                                        subprocess.run(["ip", "addr", "del", "10.231.0.1/29", "dev", CALLER], check=True)
                                        subprocess.run(["ip", "addr", "add", "10.231.0.3/29", "dev", CALLER], check=True)
                                    rebinds += 1
                                else:
                                    config = {**profile[direction], **step}
                                    if dynamic_direction:
                                        # The pinned shaper already applies the
                                        # base delay, jitter, queue and batch.
                                        # This veth qdisc supplies only the
                                        # event-relative step transition.
                                        config = {"delay": "0ms", **step}
                                    qdisc(direction, config, step.get("bits_per_second"))
                                phase_evidence.append(transition)
                                last_phase_bytes = count
                                phase += 1
                        time.sleep(0.01)
                if dynamic_direction and agent.poll() is None:
                    try:
                        agent.wait(timeout=20)
                    except subprocess.TimeoutExpired as error:
                        raise TimeoutError("Voice agent did not drain after caller exit") from error
                check_exit(agent)
            if anchor_name and anchor is None:
                raise ValueError(f"missing required Voice {anchor_name} event")
            if phase != len(steps) or row[f"{direction}_bytes"] <= initial:
                raise ValueError(f"missing live traffic across netem phases: phase={phase}/{len(steps)} bytes={row[f'{direction}_bytes']}/{initial}")
    if tcp:
        raw = {key: counters(key) for key in ("up", "down")}
        if rebinds:
            agent_data = json.loads((work / "agent.json").read_text())
            peers = [address.rpartition(":")[0] for address in agent_data.get("peer_history", [])]
            if not peers or peers[0] != "10.231.0.1" or "10.231.0.3" not in peers[1:]:
                raise ValueError("TCP agent did not observe caller reconnection after rebind")
        report = {"backend": "linux-netem", "seed": profile["seed"], "profile": scenario,
                  "anchor": anchor_name, "phase_evidence": phase_evidence,
                  "rebinds": rebinds, "raw": raw}
    else:
        native = json.loads((work / "shaper.report.json").read_text())
        report = {**native, "backend": "moq-shaper", "raw": native}
        if native_rebind:
            report["rebinds"] = native.get("rebinds", 0)
    if rebinds:
        rebind = next(item for item in phase_evidence if item["rebind"])
        if anchor is None:
            raise ValueError("rebind transition has no utterance anchor")
        if native_rebind:
            step = next(item for item in profile[direction]["steps"] if item.get("rebind"))
            observed = (shaper_start + float(step["at"].removesuffix("s")) - anchor) * 1000
            if observed < 0:
                raise ValueError("native shaper rebind preceded the utterance anchor")
            report["rebind_ms"] = observed
        else:
            report["rebind_ms"] = rebind["timestamp_ms"] - anchor * 1000
    report.update(verify=True, exit_code=0, target=target, endpoint=endpoint,
                  phase_evidence=phase_evidence,
                  veth={key: row[key] for key in ("up_bytes", "down_bytes")})
    if not native_rebind:
        report["rebinds"] = rebinds
    (work / "backend.json").write_text(json.dumps(report))


if __name__ == "__main__":
    run(*sys.argv[1:5], Path(sys.argv[5]))
