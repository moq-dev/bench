"""Packet-level Voice impairment and anti-bypass evidence."""

from __future__ import annotations

import json
import math
import tomllib
from dataclasses import dataclass
from pathlib import Path

from .. import netns
from ..netns import mismatch
from .matrix import _steps, scenario_policy


@dataclass(frozen=True)
class ImpairmentReport:
    """Unified report emitted by the Linux netem backend."""

    backend: str
    profile: str
    seed: int
    direction: str
    media_bytes: int
    impaired_bytes: int
    byte_floor: bool
    rebinds: int = 0
    raw: dict | None = None
    unsent_share: float | None = None
    rebind_ms: float | None = None
    rebind_detected_ms: float | None = None
    epoch: int = 3

    def as_dict(self) -> dict:
        result = {
            "schema_version": 1, "backend": self.backend, "profile": self.profile,
            "seed": self.seed, "direction": self.direction,
            "media_bytes": self.media_bytes, "impaired_bytes": self.impaired_bytes,
            "byte_floor": self.byte_floor, "rebinds": self.rebinds,
        }
        if self.epoch >= 4 and self.rebind_ms is not None:
            result["rebind_ms"] = self.rebind_ms
        if self.epoch >= 4:
            result["rebind_detected_ms"] = self.rebind_detected_ms
        if self.unsent_share is not None:
            result["unsent_share"] = self.unsent_share
        if self.raw is not None:
            result["raw"] = self.raw
        return result


# Every wire packet spends at least this on Ethernet, IPv4 and UDP headers.
HEADERS = 42


def unsent_share(blackout: dict, encoded_bytes: int) -> float:
    """Return the reply still sent after a downlink blackout began, per encoded byte.

    Each audio frame leaves in its own packet until the loss and many share one after it, so
    the bytes sent before cannot be compared. What followed must carry half of the reply.
    """
    try:
        lost, restored, drained, end = (
            [blackout[key]["bytes"], blackout[key]["packets"]]
            for key in ("loss_start_offered", "loss_end_offered", "loss_end_delivered", "end_delivered"))
        drops = blackout["drops"]
    except (KeyError, TypeError) as error:
        raise mismatch("blackout", "kernel counters", blackout, "missing kernel counters around the downlink blackout") from error
    if any(type(value) is not int or value < 0 for value in (*lost, *restored, *drained, *end, drops)):
        raise mismatch("blackout", "non-negative counts", blackout, "invalid kernel counters around the downlink blackout")
    if restored[0] <= lost[0] or drops <= 0:
        raise mismatch("blackout", "live drops", blackout, "the downlink blackout hit an idle link")
    # Bytes still queued when the loss began escaped it, however late they arrive.
    escaped = [max(pair) for pair in zip(drained, lost)]
    during, after = (late[0] - early[0] - HEADERS * (late[1] - early[1])
                     for late, early in ((restored, lost), (end, escaped)))
    # Dropped bytes are offered again once retransmitted, so count only the larger side.
    share = max(during, after) / encoded_bytes
    if share < 0.5:
        raise mismatch("unsent_share", ">= 0.5", share, "too little reply unsent when the downlink blackout began")
    return share


def verify_wire_series(path: Path, report: dict) -> tuple[float, float]:
    """Recover the capture clock window from cumulative veth samples."""
    first, last = None, -1
    totals = dict(up_bytes=0, down_bytes=0)
    with path.open() as stream:
        for line in stream:
            row = json.loads(line)
            at = row.get("timestamp_ms") if isinstance(row, dict) else None
            if type(at) not in (int, float) or not 0 <= at < math.inf or at <= last:
                raise ValueError("invalid wire_bytes_series.jsonl timestamp_ms")
            if first is None:
                first = at
            last = at
            for key, previous in totals.items():
                if type(row.get(key)) is not int or row[key] < previous:
                    raise ValueError(f"invalid or decreasing wire_bytes_series.jsonl {key}")
                totals[key] = row[key]
    if first is None or totals != report["veth"]:
        raise ValueError("wire_bytes_series.jsonl does not match backend.json veth totals")
    return first, last


def verify_impairment(path: Path, *, direction: str, encoded_bytes: int, profile: str,
                      seed: int, require_rebind: bool = False, require_live_reply: bool = False,
                      allow_nonrecovery: bool = False, epoch: int = 3) -> ImpairmentReport:
    """Verify netem counters and enforce the directional byte floor."""
    report = json.loads(Path(path).read_text())
    backend = report.get("backend")
    if backend != "linux-netem":
        raise mismatch("backend", "linux-netem", backend, "unsupported impairment backend")
    netns.verify_pids(report.get("pids"), {"caller", "agent"})
    if report.get("profile") != profile or type(report.get("seed")) is not int or report["seed"] != seed:
        raise mismatch("profile/seed", (profile, seed), (report.get("profile"), report.get("seed")),
                       "wrong impairment profile or seed")
    if report.get("exit_code") != 0 or report.get("verify") is not True:
        raise mismatch("exit_code/verify", (0, True), (report.get("exit_code"), report.get("verify")),
                       "impairment backend did not pass verify")
    if not isinstance(report.get("raw"), dict) or not report["raw"]:
        raise mismatch("raw", "kernel counters", report.get("raw"), "missing raw impairment backend counters")
    phases = report.get("phase_evidence")
    if not isinstance(phases, list):
        raise mismatch("phase_evidence", "list", phases, "missing impairment phase evidence")
    previous = -1
    for phase in phases:
        if not isinstance(phase, dict) or type(phase.get("phase")) is not int or phase["phase"] <= previous:
            raise mismatch("phase", f"> {previous}", phase, "invalid Linux netem phase evidence")
        if type(phase.get("counter")) is not int:
            raise mismatch("phase", "counter and timestamp", phase, "incomplete Linux netem phase evidence")
        # A blackout ends on its own schedule from its start, so this also bounds how long it lasts.
        label = f"impairment step {phase['phase']} for {profile} requested_ms={phase.get('requested_ms')}"
        netns.check_schedule(label, phase.get("scheduled_ms"), phase.get("timestamp_ms"), netns.STEP_LATE_MS)
        previous = phase["phase"]
    profile_path = Path(path).parent / "evidence/profile.toml"
    if not profile_path.is_file():
        profile_path = Path(path).parent / "profile.toml"
    if profile_path.is_file():
        configured = tomllib.loads(profile_path.read_text())
        expected_steps = configured[scenario_policy(profile)["direction"]].get("steps", [])
    else:
        expected_steps = _steps(scenario_policy(profile), seed)
    if len(expected_steps) != len(phases):
        raise mismatch("phase_evidence", len(expected_steps), len(phases), "wrong number of seed-specific impairment steps")
    anchor_ms = report.get("anchor_ms")
    if not expected_steps:
        anchor_ms = 0
    elif type(anchor_ms) not in (int, float):
        # Legacy diagnostic fixtures predate the explicit anchor. Their first
        # scheduled step still lets us validate the relative seed schedule.
        anchor_ms = phases[0]["scheduled_ms"] - netns.duration(expected_steps[0]["at"]) * 1000
    blackout = scenario_policy(profile).get("blackout_ms")
    for index, (expected, observed) in enumerate(zip(expected_steps, phases, strict=True)):
        expected_ms = netns.duration(expected["at"]) * 1000
        if index == 0 or blackout is None:
            actual_ms = observed["scheduled_ms"] - anchor_ms
            if abs(actual_ms - expected_ms) > 1:
                raise mismatch("scheduled_ms", expected_ms, actual_ms,
                               "seed-specific impairment schedule was not applied")
        else:
            previous = phases[index - 1]
            actual_ms = observed["scheduled_ms"] - previous["timestamp_ms"]
            if abs(actual_ms - blackout) > 1:
                raise mismatch("scheduled_ms", blackout, actual_ms,
                               "blackout restoration was not scheduled from the applied loss")
    if "blackout_ms" in scenario_policy(profile):
        if [phase.get("loss_by_direction") for phase in phases] != [dict(up=loss, down=loss) for loss in (1, 0)]:
            raise ValueError("missing bidirectional blackout or restoration")
    if type(encoded_bytes) is not int or encoded_bytes <= 0:
        raise mismatch("encoded_bytes", "> 0", encoded_bytes, "invalid encoded media byte count")
    counters = report.get("veth", {})
    raw_counters = report["raw"]
    for way in ("up", "down"):
        wire = counters.get(f"{way}_bytes")
        if type(wire) is not int or wire <= 0:
            raise mismatch(f"veth.{way}_bytes", "> 0", wire, "media did not cross the impaired veth in both directions")
        reading = raw_counters.get(way, {})
        qdisc = reading.get("qdisc", {})
        tx_bytes = reading.get("tx_bytes")
        if qdisc.get("kind") != "netem" or type(tx_bytes) is not int or tx_bytes <= 0:
            raise mismatch(way, "kernel netem counters", reading, "missing positive kernel netem counters")
        if type(qdisc.get("bytes")) is not int or qdisc["bytes"] <= 0:
            raise mismatch(f"raw.{way}.qdisc.bytes", "> 0", qdisc.get("bytes"), "netem queue saw no traffic")
        options = qdisc.get("options")
        kernel_seed = options.get("seed") if isinstance(options, dict) else None
        if type(kernel_seed) is not int or kernel_seed != seed:
            raise mismatch(f"raw.{way}.qdisc.options.seed", seed, kernel_seed, "kernel netem seed readback failed")
    wire = counters[f"{direction}_bytes"]
    if 2 * wire < encoded_bytes:
        raise mismatch(f"veth.{direction}_bytes", f">= {encoded_bytes / 2}", wire, "impaired veth byte floor failed")
    raw = raw_counters[direction]
    qdisc = raw["qdisc"]
    impaired = min(raw["tx_bytes"], qdisc["bytes"])
    if 2 * impaired < encoded_bytes:
        raise mismatch(f"{direction}.bytes", f">= {encoded_bytes / 2}", impaired, "impaired netem byte floor failed")
    rebinds = report.get("rebinds", 0)
    nonrecovery = require_rebind and allow_nonrecovery and rebinds == 0
    if type(rebinds) is not int or rebinds < 0 or (require_rebind and rebinds < 1 and not nonrecovery):
        raise mismatch("rebinds", f">= {int(require_rebind)}", rebinds, "missing live rebind transition")
    rebind_ms = report.get("rebind_ms")
    if allow_nonrecovery and require_rebind and report.get("rebind_verified") is not True:
        raise mismatch("rebind_verified", True, report.get("rebind_verified"), "kernel veth address rotation was not verified")
    if allow_nonrecovery and require_rebind and (type(rebind_ms) not in (int, float) or rebind_ms < 0):
        raise mismatch("rebind_ms", "non-negative timestamp", rebind_ms, "missing kernel NAT rebind timing")
    detected = report.get("rebind_detected_ms")
    if detected is not None and (type(detected) not in (int, float) or detected < 0):
        raise mismatch("rebind_detected_ms", "null or non-negative timestamp", detected, "invalid adapter rebind detection timing")
    share = unsent_share(report.get("blackout"), encoded_bytes) if require_live_reply else None
    return ImpairmentReport(backend, profile, seed, direction, encoded_bytes, impaired, True, rebinds, report, share,
                            rebind_ms if epoch >= 4 else None, detected if epoch >= 4 else None, epoch)


def write_impairment_report(path: Path, report: ImpairmentReport) -> None:
    """Write one validated, unified impairment report atomically."""
    path = Path(path)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(report.as_dict(), indent=2, sort_keys=True) + "\n")
    temporary.replace(path)
