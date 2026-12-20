"""Packet-level Voice impairment backends and anti-bypass evidence."""

from __future__ import annotations

import json
import os
import subprocess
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
                 namespace_pid: int | None = None):
        if not interface or "/" in interface or interface in ("lo", "any"):
            raise ValueError("wire sampler requires a dedicated media interface")
        if interval_s <= 0:
            raise ValueError("wire sampling interval must be positive")
        self.interface, self.output, self.interval_s = interface, Path(output), interval_s
        self.namespace_pid = namespace_pid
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
                        direction: str = "up") -> list[str]:
    """Build an unprivileged two-netns media-only veth command."""
    if not all(isinstance(value, str) and value and "/" not in value for value in (caller, agent, veth_caller, veth_agent)):
        raise ValueError("invalid namespace or veth name")
    if type(delay_ms) is not int or delay_ms < 0 or not 0 <= loss_pct <= 100:
        raise ValueError("invalid netem impairment")
    # The outer user namespace owns both network namespaces. No host network,
    # loopback, CDP, or signaling interface is shared with the media veth.
    script = [
        "set -eu",
        f"ip netns add {caller}", f"ip netns add {agent}",
        f"ip link add {veth_caller} type veth peer name {veth_agent}",
        f"ip link set {veth_caller} netns {caller}", f"ip link set {veth_agent} netns {agent}",
        f"ip -n {caller} addr add 10.231.0.1/30 dev {veth_caller}",
        f"ip -n {agent} addr add 10.231.0.2/30 dev {veth_agent}",
        f"ip -n {caller} link set lo up", f"ip -n {agent} link set lo up",
        f"ip -n {caller} link set {veth_caller} up", f"ip -n {agent} link set {veth_agent} up",
        f"tc -n {caller} qdisc replace dev {veth_caller} root netem delay {delay_ms}ms loss {loss_pct}%",
        f"tc -n {agent} qdisc replace dev {veth_agent} root netem delay {delay_ms}ms loss {loss_pct}%",
    ]
    if rotate_ip:
        script.append(f"ip -n {caller} addr replace 10.231.0.3/30 dev {veth_caller}")
    if rate_bps is not None:
        if rate_bps <= 0:
            raise ValueError("netem rate must be positive")
        script.extend([f"tc -n {caller} qdisc add dev {veth_caller} parent 1:1 handle 10: tbf rate {rate_bps}bit burst 32kbit latency 500ms",
                       f"tc -n {agent} qdisc add dev {veth_agent} parent 1:1 handle 10: tbf rate {rate_bps}bit burst 32kbit latency 500ms"])
    for at, rate in steps:
        if at < 0 or rate <= 0:
            raise ValueError("invalid netem step")
        script.append(f"(sleep {at}; tc -n {caller} qdisc change dev {veth_caller} parent 1:1 handle 10: tbf rate {rate}bit burst 32kbit latency 500ms; tc -n {agent} qdisc change dev {veth_agent} parent 1:1 handle 10: tbf rate {rate}bit burst 32kbit latency 500ms) &")
    if report:
        escaped = report.replace("'", "'\\''")
        trap = (f"up=$(ip -n {caller} -s link show dev {veth_caller} | awk \"/TX:/{{getline; print \\\\$1}}\"); "
                f"down=$(ip -n {agent} -s link show dev {veth_agent} | awk \"/RX:/{{getline; print \\\\$1}}\"); "
                f"printf \"{{\\\"backend\\\":\\\"linux-netem\\\",\\\"profile\\\":\\\"{profile}\\\",\\\"seed\\\":{seed},\\\"direction\\\":\\\"{direction}\\\",\\\"verify\\\":true,\\\"exit_code\\\":0,\\\"rebinds\\\":0,\\\"raw\\\":{{\\\"tc\\\":true}},\\\"veth\\\":{{\\\"up_bytes\\\":%s,\\\"down_bytes\\\":%s}}}}\\\\n\" \"${{up:-0}}\" \"${{down:-0}}\" > '{escaped}'; "
                f"ip netns del {caller}; ip netns del {agent}")
        script.append(f"trap '{trap}' EXIT")
    else:
        script.append(f"trap 'ip netns del {caller}; ip netns del {agent}' EXIT")
    script.append("sleep infinity")
    script.insert(0, "mount --make-rprivate /; mkdir -p /run/netns; mount -t tmpfs tmpfs /run/netns")
    return ["unshare", "-Urmn", "--map-root-user", "sh", "-c", "; ".join(script)]


def run_linux_netem(command: list[str], report: Path, *, timeout: float | None = None) -> None:
    """Run the namespace harness and fail on any setup or tc verification error."""
    if not command or command[0] != "unshare":
        raise ValueError("Linux netem must run in an unprivileged user namespace")
    result = subprocess.run(command, check=False, timeout=timeout, capture_output=True, text=True)
    if result.returncode:
        raise subprocess.CalledProcessError(result.returncode, command, result.stdout, result.stderr)
    if not Path(report).is_file():
        raise ValueError("netem harness did not emit impairment.report.json")


class ImpairmentBoundary:
    """Own the lifetime of the selected impairment process for one cell."""

    def __init__(self, process: subprocess.Popen, endpoint: str, report: Path):
        self.process, self.endpoint, self.report = process, endpoint, Path(report)

    @classmethod
    def linux_netem(cls, command: list[str], endpoint: str, report: Path) -> "ImpairmentBoundary":
        if not command or command[0] != "unshare":
            raise ValueError("netem boundary must use unshare")
        process = subprocess.Popen(command, start_new_session=True)
        return cls(process, endpoint, report)

    @classmethod
    def moq_shaper(cls, profile: Path, target: str, report: Path) -> "ImpairmentBoundary":
        command = ["moq-shaper", "--profile", str(profile), "--listen", "127.0.0.2:0",
                   "--target", target, "--report", str(report)]
        process = subprocess.Popen(command, stdout=subprocess.PIPE, text=True)
        line = process.stdout.readline().strip() if process.stdout else ""
        endpoint = line.split()[1] if line.startswith("shaper:") and len(line.split()) > 1 else ""
        if not endpoint:
            process.kill()
            process.wait()
            raise ValueError("moq-shaper did not announce a media endpoint")
        return cls(process, endpoint, report)

    def close(self) -> None:
        try:
            os.killpg(self.process.pid, 15)
        except ProcessLookupError:
            pass
        self.process.wait()
        if self.process.returncode not in (0, -15, -9):
            raise subprocess.CalledProcessError(self.process.returncode, self.process.args)
        if not self.report.is_file():
            raise ValueError("impairment boundary did not emit a report")
