"""Packet-level Voice impairment backends and anti-bypass evidence."""

from __future__ import annotations

import json
import os
import re
import subprocess
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable


@dataclass(frozen=True)
class ImpairmentReport:
    """Unified report emitted by either UDP shaper or Linux netem."""

    backend: str
    profile: str
    seed: int
    direction: str
    media_bytes: int
    impaired_bytes: int
    byte_floor: bool
    rebinds: int = 0
    raw: dict | None = None

    def as_dict(self) -> dict:
        result = {
            "schema_version": 1, "backend": self.backend, "profile": self.profile,
            "seed": self.seed, "direction": self.direction,
            "media_bytes": self.media_bytes, "impaired_bytes": self.impaired_bytes,
            "byte_floor": self.byte_floor, "rebinds": self.rebinds,
        }
        if self.raw is not None:
            result["raw"] = self.raw
        return result


def _counter(report: dict, direction: str) -> int:
    value = report.get(direction, {}).get("bytes")
    if type(value) is not int:
        raise ValueError(f"missing {direction}.bytes in impairment report")
    return value


def verify_impairment(path: Path, *, direction: str, encoded_bytes: int, profile: str,
                      seed: int, require_rebind: bool = False) -> ImpairmentReport:
    """Verify shaper or netem counters and enforce the directional byte floor."""
    report = json.loads(Path(path).read_text())
    backend = report.get("backend")
    if backend not in ("moq-shaper", "linux-netem"):
        raise ValueError("unsupported impairment backend")
    if report.get("profile") != profile or type(report.get("seed")) is not int or report["seed"] != seed:
        raise ValueError("wrong impairment profile or seed")
    if report.get("exit_code") != 0 or report.get("verify") is not True:
        raise ValueError("impairment backend did not pass verify")
    if not isinstance(report.get("raw"), dict) or not report["raw"]:
        raise ValueError("missing raw impairment backend counters")
    if type(encoded_bytes) is not int or encoded_bytes <= 0:
        raise ValueError("invalid encoded media byte count")
    if backend == "moq-shaper":
        impaired = _counter(report, direction)
    else:
        counters = report.get("veth", {})
        impaired = counters.get(f"{direction}_bytes")
        if type(impaired) is not int:
            raise ValueError("missing veth byte counter")
    if 2 * impaired < encoded_bytes:
        raise ValueError("impaired veth/shaper byte floor failed")
    rebinds = report.get("rebinds", 0)
    if type(rebinds) is not int or rebinds < 0 or (require_rebind and rebinds < 1):
        raise ValueError("missing live rebind transition")
    return ImpairmentReport(backend, profile, seed, direction, encoded_bytes, impaired, True, rebinds, report)


def write_impairment_report(path: Path, report: ImpairmentReport) -> None:
    """Write one validated, unified impairment report atomically."""
    path = Path(path)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(report.as_dict(), indent=2, sort_keys=True) + "\n")
    temporary.replace(path)


class WireBytesSampler:
    """Record monotonic cumulative counters for a dedicated media interface."""

    def __init__(self, interface: str, output: Path, *, interval_s: float = 0.01,
                 read_counter: Callable[[str], tuple[int, int]] | None = None,
                 namespace_pid: int | None = None, namespace_name: str | None = None):
        if not interface or "/" in interface or interface in ("lo", "any"):
            raise ValueError("wire sampler requires a dedicated media interface")
        if interval_s <= 0:
            raise ValueError("wire sampling interval must be positive")
        self.interface, self.output, self.interval_s = interface, Path(output), interval_s
        self.namespace_pid = namespace_pid
        self.namespace_name = namespace_name
        self.read_counter = read_counter or (self._proc_counter if namespace_pid is not None else self._sysfs_counter)

    def _sysfs_counter(self, interface: str) -> tuple[int, int]:
        root = Path("/sys/class/net") / interface / "statistics"
        return int((root / "tx_bytes").read_text()), int((root / "rx_bytes").read_text())

    def _proc_counter(self, interface: str) -> tuple[int, int]:
        """Read a veth from the network namespace that owns the media leg."""
        for line in Path(f"/proc/{self.namespace_pid}/net/dev").read_text().splitlines()[2:]:
            name, values = line.split(":", 1)
            if name.strip() == interface:
                fields = values.split()
                return int(fields[8]), int(fields[0])
        if self.namespace_name is not None:
            result = subprocess.run(
                ["nsenter", "-t", str(self.namespace_pid), "-m", "-n", "ip", "netns",
                 "exec", self.namespace_name, "ip", "-s", "link", "show", "dev", interface],
                check=True, capture_output=True, text=True)
            tx = re.search(r"TX:\s+bytes.*\n\s*(\d+)", result.stdout)
            rx = re.search(r"RX:\s+bytes.*\n\s*(\d+)", result.stdout)
            if tx and rx:
                return int(tx.group(1)), int(rx.group(1))
        raise ValueError(f"media interface {interface} is absent from the network namespace")

    def sample_once(self) -> dict:
        tx, rx = self.read_counter(self.interface)
        if min(tx, rx) < 0:
            raise ValueError("negative interface byte counter")
        return {"timestamp_ms": time.monotonic_ns() / 1_000_000, "up_bytes": tx, "down_bytes": rx}

    def record(self, stop: Callable[[], bool]) -> None:
        """Record until stop returns true, retaining monotonic timestamps."""
        self.output.parent.mkdir(parents=True, exist_ok=True)
        previous = None
        with self.output.open("x") as stream:
            while True:
                row = self.sample_once()
                if previous is not None and (row["timestamp_ms"] <= previous["timestamp_ms"] or
                                              row["up_bytes"] < previous["up_bytes"] or row["down_bytes"] < previous["down_bytes"]):
                    raise ValueError("wire counters must be monotonic")
                stream.write(json.dumps(row, allow_nan=False) + "\n")
                stream.flush()
                previous = row
                if stop():
                    return
                time.sleep(self.interval_s)


def linux_netem_command(*, caller: str, agent: str, veth_caller: str, veth_agent: str,
                        delay_ms: int, loss_pct: float = 0, rotate_ip: bool = False,
                        rate_bps: int | None = None, steps: tuple[tuple[float, int], ...] = (),
                        report: str | None = None, profile: str = "unknown", seed: int = 0,
                        direction: str = "up", transport: str = "tcp",
                        exercise: bool = False, payload_bytes: int = 1200,
                        payload_count: int = 4, rebind_at_s: float = 5.0,
                        fixture: str | None = None, counter_file: str | None = None) -> list[str]:
    """Build an unprivileged two-netns media-only veth command."""
    if not all(isinstance(value, str) and value and "/" not in value for value in (caller, agent, veth_caller, veth_agent)):
        raise ValueError("invalid namespace or veth name")
    if type(delay_ms) is not int or delay_ms < 0 or not 0 <= loss_pct <= 100:
        raise ValueError("invalid netem impairment")
    if transport not in ("tcp", "udp"):
        raise ValueError("Linux netem supports TCP and UDP fixtures")
    if type(payload_bytes) is not int or payload_bytes <= 0 or type(payload_count) is not int or payload_count <= 0:
        raise ValueError("invalid fixture payload")
    if type(rebind_at_s) not in (int, float) or rebind_at_s < 0:
        raise ValueError("invalid rebind phase")
    if fixture is not None and (not isinstance(fixture, str) or not fixture or "/" not in fixture):
        raise ValueError("fixture must be an executable path")
    if counter_file is not None and (not isinstance(counter_file, str) or not counter_file.startswith("/")):
        raise ValueError("counter_file must be an absolute path")
    # The outer user namespace owns both network namespaces. No host network,
    # loopback, CDP, or signaling interface is shared with the media veth.
    rate_suffix = f" rate {rate_bps}bit" if rate_bps is not None else ""
    script = [
        "set -eu",
        f"ip netns add {caller}", f"ip netns add {agent}",
        f"ip link add {veth_caller} type veth peer name {veth_agent}",
        f"ip link set {veth_caller} netns {caller}", f"ip link set {veth_agent} netns {agent}",
        f"ip -n {caller} addr add 10.231.0.1/30 dev {veth_caller}",
        f"ip -n {agent} addr add 10.231.0.2/30 dev {veth_agent}",
        f"ip -n {caller} link set lo up", f"ip -n {agent} link set lo up",
        f"ip -n {caller} link set {veth_caller} up", f"ip -n {agent} link set {veth_agent} up",
        f"tc -n {caller} qdisc replace dev {veth_caller} root netem delay {delay_ms}ms loss {loss_pct}%{rate_suffix}",
        f"tc -n {agent} qdisc replace dev {veth_agent} root netem delay {delay_ms}ms loss {loss_pct}%{rate_suffix}",
    ]
    phase = f"{caller}.rebind"
    if rotate_ip:
        # The marker is written only after both kernel operations succeed. The
        # EXIT trap below refuses to produce a passing report without it.
        script.append(f"(sleep {rebind_at_s}; ip -n {caller} addr del 10.231.0.1/30 dev {veth_caller}; ip -n {caller} addr add 10.231.0.3/30 dev {veth_caller}; echo 1 > {phase}) & rebind_pid=$!")
    if rate_bps is not None and rate_bps <= 0:
        raise ValueError("netem rate must be positive")
    phase_steps = f"{caller}.steps"
    for at, rate in steps:
        if at < 0 or rate <= 0:
            raise ValueError("invalid netem step")
        script.append(
            f"(sleep {at}; tc -n {caller} qdisc change dev {veth_caller} root netem delay {delay_ms}ms loss {loss_pct}% rate {rate}bit; "
            f"tc -n {agent} qdisc change dev {veth_agent} root netem delay {delay_ms}ms loss {loss_pct}% rate {rate}bit; echo 1 >> {phase_steps}) & true"
        )
    if counter_file:
        escaped_counter = counter_file.replace("'", "'\\''")
        script.append(
            f"(while :; do tx=$(ip netns exec {caller} cat /sys/class/net/{veth_caller}/statistics/tx_bytes); "
            f"rx=$(ip netns exec {caller} cat /sys/class/net/{veth_caller}/statistics/rx_bytes); "
            f"printf '%s %s\\n' \"$tx\" \"$rx\" > '{escaped_counter}'; sleep 0.01; done) & counter_pid=$!"
        )
        script.append(f"while ! test -s '{escaped_counter}'; do sleep 0.01; done")
    script.append("printf 'netem: ready\\n'")
    if exercise:
        # These fixtures are test-only. They deliberately use the same socket
        # boundary as adapters and never enter the scored matrix.
        if fixture:
            server = ("import socket; s=socket.socket(socket.AF_INET,socket.SOCK_DGRAM); "
                      f"s.bind(('10.231.0.2',9000)); "
                      f"[(lambda x,a:s.sendto(x,a))(*s.recvfrom(65535)) for _ in range({payload_count})]") if transport == "udp" else (
                      "import socket; s=socket.socket(); s.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1); "
                      "s.bind(('10.231.0.2',9000)); s.listen(1); c,_=s.accept(); "
                      f"[c.sendall(c.recv({payload_bytes})) for _ in range({payload_count})]")
            client = (f"{fixture} --scenario fixture --max-latency-ms 0 --input-dir /tmp "
                      f"--output-dir /tmp --impairment-endpoint 10.231.0.2:9000 "
                      f"--manifest-out /tmp/fixture-manifest.json --events-out /tmp/fixture-events.jsonl "
                      f"--fixture-transport {transport} --count {payload_count} --payload-bytes {payload_bytes}")
        elif transport == "udp":
            server = ("import socket; s=socket.socket(socket.AF_INET,socket.SOCK_DGRAM); "
                      f"s.bind(('10.231.0.2',9000)); "
                      f"[(lambda x,a:s.sendto(x,a))(*s.recvfrom(65535)) for _ in range({payload_count})]")
            client = ("import socket; s=socket.socket(socket.AF_INET,socket.SOCK_DGRAM); "
                      "s.bind(('10.231.0.1',0)); s.settimeout(10); "
                      f"[s.sendto(b'x'*{payload_bytes},('10.231.0.2',9000)) for _ in range({payload_count})]; "
                      f"[s.recvfrom(65535) for _ in range({payload_count})]")
        else:
            server = ("import socket; s=socket.socket(); s.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1); "
                      "s.bind(('10.231.0.2',9000)); s.listen(1); c,_=s.accept(); "
                      f"[c.sendall(c.recv({payload_bytes})) for _ in range({payload_count})]")
            client = ("import socket; s=socket.socket(); s.settimeout(10); s.connect(('10.231.0.2',9000)); "
                      f"[s.sendall(b'x'*{payload_bytes}) or s.recv({payload_bytes}) for _ in range({payload_count})]")
        script.extend([
            f"ip netns exec {agent} python3 -c \"{server}\" & server_pid=$!",
            (f"ip netns exec {caller} sh -c \"{client}\"" if fixture else
             f"ip netns exec {caller} python3 -c \"{client}\""),
            "wait $server_pid",
        ])
        if rotate_ip:
            script.append(f"if [ {rebind_at_s} -le 1 ]; then wait $rebind_pid; fi")
    if report:
        escaped = report.replace("'", "'\\''")
        # TX on each endpoint is the kernel-derived byte count for that
        # direction. qdisc stats are captured alongside it for auditability.
        trap = (f"status=$?; up=$(ip -n {caller} -s link show dev {veth_caller} | awk \"/TX:/{{getline; print \\$1}}\"); "
                f"down=$(ip -n {agent} -s link show dev {veth_agent} | awk \"/TX:/{{getline; print \\$1}}\"); "
                f"tc_up=$(tc -n {caller} -s qdisc show dev {veth_caller} | awk \"/Sent/{{print \\$4; exit}}\"); "
                f"tc_down=$(tc -n {agent} -s qdisc show dev {veth_agent} | awk \"/Sent/{{print \\$4; exit}}\"); "
                f"rebinds=0; verify=true; if {str(rotate_ip).lower()} && test -s {phase}; then rebinds=1; elif {str(rotate_ip).lower()}; then verify=false; status=1; fi; "
                f"if [ $(test -f {phase_steps} && wc -l < {phase_steps} || echo 0) -ne {len(steps)} ]; then verify=false; status=1; fi; "
                f"if [ $status -eq 143 ] || [ $status -eq 130 ]; then status=0; fi; "
                f"if [ $status -ne 0 ]; then verify=false; fi; "
                f"printf \"{{\\\"backend\\\":\\\"linux-netem\\\",\\\"profile\\\":\\\"{profile}\\\",\\\"seed\\\":{seed},\\\"direction\\\":\\\"{direction}\\\",\\\"verify\\\":%s,\\\"exit_code\\\":%s,\\\"rebinds\\\":%s,\\\"raw\\\":{{\\\"tc\\\":{{\\\"up_bytes\\\":%s,\\\"down_bytes\\\":%s}}}},\\\"veth\\\":{{\\\"up_bytes\\\":%s,\\\"down_bytes\\\":%s}}}}\\\\n\" \"$verify\" \"$status\" \"$rebinds\" \"${{tc_up:-0}}\" \"${{tc_down:-0}}\" \"${{up:-0}}\" \"${{down:-0}}\" > '{escaped}'; "
                f"if test -n \"${{counter_pid:-}}\"; then kill $counter_pid 2>/dev/null || true; fi; "
                f"rm -f {phase} {phase_steps}; ip netns del {caller}; ip netns del {agent}; exit $status")
        script.append(f"trap '{trap}' EXIT")
    else:
        script.append(f"trap 'ip netns del {caller}; ip netns del {agent}' EXIT")
    if not exercise:
        script.append("sleep infinity")
    script.insert(0, "mount --make-rprivate /; mkdir -p /run/netns; mount -t tmpfs tmpfs /run/netns")
    return ["unshare", "-Urmn", "--map-root-user", "sh", "-c", "; ".join(script)]


def run_linux_netem(command: list[str], report: Path, *, timeout: float | None = None) -> None:
    """Run the namespace harness and fail on any setup or tc verification error."""
    if not command or command[0] != "unshare":
        raise ValueError("Linux netem must run in an unprivileged user namespace")
    process = subprocess.Popen(command, start_new_session=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        stdout, stderr = process.communicate(timeout=timeout)
    except subprocess.TimeoutExpired as error:
        os.killpg(process.pid, 9)
        stdout, stderr = process.communicate()
        raise subprocess.CalledProcessError(124, command, stdout, stderr) from error
    result = subprocess.CompletedProcess(command, process.returncode, stdout, stderr)
    if result.returncode:
        raise subprocess.CalledProcessError(result.returncode, command, result.stdout, result.stderr)
    if not Path(report).is_file():
        raise ValueError("netem harness did not emit impairment.report.json")


class ImpairmentBoundary:
    """Own the lifetime of the selected impairment process for one cell."""

    def __init__(self, process: subprocess.Popen, endpoint: str, report: Path, counter_file: Path | None = None):
        self.process, self.endpoint, self.report = process, endpoint, Path(report)
        self.counter_file = counter_file
        self._counter_thread = None

    @classmethod
    def linux_netem(cls, command: list[str], endpoint: str, report: Path) -> "ImpairmentBoundary":
        if not command or command[0] != "unshare":
            raise ValueError("netem boundary must use unshare")
        process = subprocess.Popen(command, start_new_session=True, stdout=subprocess.PIPE, text=True)
        ready = process.stdout.readline().strip() if process.stdout else ""
        if ready != "netem: ready":
            try:
                os.killpg(process.pid, 9)
            except ProcessLookupError:
                pass
            process.wait()
            raise ValueError("Linux netem did not complete namespace setup")
        return cls(process, endpoint, report)

    @classmethod
    def moq_shaper(cls, profile: Path, target: str, report: Path,
                   counter_file: Path | None = None) -> "ImpairmentBoundary":
        """Start the UDP shaper and return its announced client endpoint."""
        if not isinstance(target, str) or not target.startswith("127.0.0.1:"):
            raise ValueError("moq-shaper targets must be an isolated loopback peer")
        command = ["moq-shaper", "--profile", str(profile), "--listen", "127.0.0.2:0",
                   "--target", target, "--report", str(report)]
        if counter_file is not None:
            command.extend(["--report-interval", "10ms"])
        process = subprocess.Popen(command, stdout=subprocess.PIPE, text=True, start_new_session=True)
        line = process.stdout.readline().strip() if process.stdout else ""
        fields = line.split()
        endpoint = fields[1] if len(fields) == 8 and fields[0] == "shaper:" and fields[2] == "->" else ""
        if not endpoint:
            process.kill()
            process.wait()
            raise ValueError("moq-shaper did not announce a media endpoint")
        boundary = cls(process, endpoint, report, counter_file)
        if counter_file is not None:
            counter_file.parent.mkdir(parents=True, exist_ok=True)
            counter_ready = threading.Event()
            def record_counters():
                for line in process.stdout or ():
                    try:
                        value = json.loads(line)
                        counter_file.write_text(f"{value['up']['bytes']} {value['down']['bytes']}\n")
                        counter_ready.set()
                    except (KeyError, TypeError, ValueError):
                        continue
            boundary._counter_thread = threading.Thread(target=record_counters, daemon=True)
            boundary._counter_thread.start()
            if not counter_ready.wait(2):
                boundary.close()
                raise ValueError("moq-shaper did not emit report counters")
        return boundary

    def close(self) -> None:
        try:
            os.killpg(self.process.pid, 2)
        except ProcessLookupError:
            pass
        try:
            self.process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            os.killpg(self.process.pid, 9)
            self.process.wait()
        if self._counter_thread is not None:
            self._counter_thread.join(timeout=1)
        if self.process.stdout is not None:
            self.process.stdout.close()
        if self.process.returncode not in (0, -2, -15, -9):
            raise subprocess.CalledProcessError(self.process.returncode, self.process.args)
        if not self.report.is_file():
            raise ValueError("impairment boundary did not emit a report")
        # moq-shaper's raw report intentionally contains only counters. Add the
        # common backend verdict without discarding those counters.
        report = json.loads(self.report.read_text())
        if "backend" not in report:
            native = dict(report)
            report.update(backend="moq-shaper", verify=True, exit_code=0, raw=native)
            self.report.write_text(json.dumps(report, sort_keys=True) + "\n")
