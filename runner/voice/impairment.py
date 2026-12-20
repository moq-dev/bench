"""Packet-level Voice impairment backends and anti-bypass evidence."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path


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
    phases = report.get("phase_evidence")
    if backend == "linux-netem" or phases is not None:
        if not isinstance(phases, list):
            raise ValueError("missing impairment phase evidence")
        previous = -1
        for phase in phases:
            if not isinstance(phase, dict) or type(phase.get("phase")) is not int or phase["phase"] <= previous:
                raise ValueError("invalid Linux netem phase evidence")
            if type(phase.get("counter")) is not int or type(phase.get("timestamp_ms")) not in (int, float):
                raise ValueError("incomplete Linux netem phase evidence")
            previous = phase["phase"]
    if type(encoded_bytes) is not int or encoded_bytes <= 0:
        raise ValueError("invalid encoded media byte count")
    counters = report.get("veth", {})
    wire = counters.get(f"{direction}_bytes")
    if type(wire) is not int or 2 * wire < encoded_bytes:
        raise ValueError("impaired veth byte floor failed")
    if backend == "moq-shaper":
        impaired = _counter(report, direction)
    else:
        raw = report["raw"].get(direction, {})
        qdisc = raw.get("qdisc", {})
        if qdisc.get("kind") != "netem" or type(raw.get("tx_bytes")) is not int:
            raise ValueError("missing kernel netem counters")
        impaired = min(raw["tx_bytes"], _counter({"qdisc": qdisc}, "qdisc"))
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
