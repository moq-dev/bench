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


def qdisc(direction, config, rate):
    interface = CALLER if direction == "up" else AGENT
    command = ["tc"] if direction == "up" else ["tc", "-n", "agent"]
    command += ["qdisc", "replace", "dev", interface, "root", "netem", "delay", config["delay"]]
    if rate:
        command += ["rate", f"{rate}bit"]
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


@contextmanager
def process(command, **kwargs):
    with subprocess.Popen(command, **kwargs) as child:
        try:
            yield child
        finally:
            if child.poll() is None:
                child.kill()


@contextmanager
def route(target, work, profile, tcp):
    if tcp:
        for direction in ("up", "down"):
            config = profile[direction]
            qdisc(direction, config, config.get("rate", {}).get("bits_per_second"))
        yield target, None
        return
    command = [*IN_AGENT, "moq-shaper", "--listen", f"{REMOTE}:0", "--target", target,
               "--profile", work / "profile.toml", "--report", work / "shaper.report.json"]
    with process(command, stdout=subprocess.PIPE, text=True) as shaper:
        ready = shaper.stdout.readline().strip()
        suffix = f" -> {target}, seed {profile['seed']}, profile {profile['name']}"
        match = re.fullmatch(rf"shaper: ({re.escape(REMOTE)}:[0-9]+){re.escape(suffix)}", ready)
        if not match:
            raise ValueError(f"shaper failed to bind: {ready}")
        yield match[1], shaper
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
    direction = scenario_policy(scenario)["direction"]
    steps = profile[direction].get("steps", []) if tcp else []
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
        with route(target, work, profile, tcp) as (endpoint, shaper):
            phase = 0
            rebinds = 0
            start = time.monotonic()
            with (work / "wire_bytes_series.jsonl").open("x") as stream:
                previous = wire()
                baseline = previous[f"{direction}_bytes"]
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
                        if caller.returncode == agent.returncode == 0:
                            break
                        if phase < len(steps):
                            step = steps[phase]
                            if time.monotonic() - start >= float(step["at"].removesuffix("s")):
                                count = row[f"{direction}_bytes"]
                                if count <= baseline:
                                    raise ValueError("no traffic before netem transition")
                                if step.get("rebind"):
                                    subprocess.run(["ip", "addr", "del", "10.231.0.1/29", "dev", CALLER], check=True)
                                    subprocess.run(["ip", "addr", "add", "10.231.0.3/29", "dev", CALLER], check=True)
                                    rebinds += 1
                                else:
                                    qdisc(direction, profile[direction], step["bits_per_second"])
                                baseline = count
                                phase += 1
                        time.sleep(0.01)
            if phase != len(steps) or row[f"{direction}_bytes"] <= baseline:
                raise ValueError("missing live traffic across netem phases")
    if tcp:
        raw = {key: counters(key) for key in ("up", "down")}
        if rebinds:
            agent_data = json.loads((work / "agent.json").read_text())
            peers = [address.rpartition(":")[0] for address in agent_data.get("peer_history", [])]
            if not peers or peers[0] != "10.231.0.1" or "10.231.0.3" not in peers[1:]:
                raise ValueError("TCP agent did not observe caller reconnection after rebind")
        report = {"backend": "linux-netem", "seed": profile["seed"], "profile": scenario,
                  "rebinds": rebinds, "raw": raw}
    else:
        native = json.loads((work / "shaper.report.json").read_text())
        report = {**native, "backend": "moq-shaper", "raw": native}
    report.update(verify=True, exit_code=0, target=target, endpoint=endpoint,
                  veth={key: row[key] for key in ("up_bytes", "down_bytes")})
    (work / "backend.json").write_text(json.dumps(report))


if __name__ == "__main__":
    run(*sys.argv[1:5], Path(sys.argv[5]))
