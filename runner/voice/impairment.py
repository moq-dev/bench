"""Packet-level Voice impairment and anti-bypass evidence."""

from __future__ import annotations

import json
import math
from dataclasses import dataclass
from pathlib import Path

from grader.voice.recovery import graded_outages
from .. import netns, flows, cross_traffic, wire as wire_mod
from ..netns import mismatch
from .matrix import VOICE_EPOCH, impairment_steps, scenario_policy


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

    def as_dict(self) -> dict:
        result = {
            "schema_version": 1, "backend": self.backend, "profile": self.profile,
            "seed": self.seed, "direction": self.direction,
            "media_bytes": self.media_bytes, "impaired_bytes": self.impaired_bytes,
            "byte_floor": self.byte_floor, "rebinds": self.rebinds,
        }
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


def verify_rebind(report: dict) -> None:
    """Require the kernel's own proof of the address change, whether or not the stack followed it.

    Published times count from the start of the utterance. The host clock appears only in the phase evidence.
    """
    def number(value):
        return type(value) in (int, float) and math.isfinite(value)

    if report.get("rebind_verified") is not True:
        raise mismatch("rebind_verified", True, report.get("rebind_verified"), "the kernel did not confirm the address change")
    steps = [phase for phase in report["phase_evidence"] if phase.get("rebind") is True]
    anchor, at = report.get("anchor_ms"), report.get("rebind_ms")
    if len(steps) != 1 or not all(map(number, (anchor, at, steps[0].get("rebound_ms"), steps[0].get("requested_ms")))):
        raise mismatch("rebind_ms", "one timed address change", (anchor, at, steps), "missing NAT rebind timing")
    if at < 0 or abs(steps[0]["rebound_ms"] - anchor - at) > 1e-3:
        raise mismatch("rebind_ms", steps[0]["rebound_ms"] - anchor, at, "rebind_ms does not match the address change")
    if "rebind_detected_ms" not in report:
        raise mismatch("rebind_detected_ms", "time or null", "missing", "missing the stack's own detection")
    detected = report["rebind_detected_ms"]
    # The address is gone from the moment the change is requested. Losing the call sooner is another fault.
    if detected is not None and (not number(detected) or detected < steps[0]["requested_ms"] - anchor):
        raise mismatch("rebind_detected_ms", f">= {steps[0]['requested_ms'] - anchor}", detected,
                       "the stack cannot detect a rebind before it happens")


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


def verify_offset_schedule(report: dict, phases: list[dict], policy: dict, seed: int) -> None:
    """Require the seed's own blackout from the locked policy, whatever profile the capture was given."""
    anchor = report.get("anchor_ms")
    if type(anchor) not in (int, float):
        raise mismatch("anchor_ms", "timestamp", anchor, "missing the event that the blackout is timed from")
    start, end = (netns.duration(step["at"]) for step in impairment_steps(policy, seed))
    # The end is due a full blackout after the loss really began, so a late start never shortens it.
    for phase, at, due in zip(phases, (start, end), (anchor + start * 1000, phases[0]["timestamp_ms"] + policy["blackout_ms"]), strict=True):
        found = phase.get("at_s"), phase["scheduled_ms"]
        if found != (at, due):
            raise mismatch("at_s/scheduled_ms", (at, due), found, f"impairment step {phase['phase']} is not where the policy puts seed {seed}")


def verify_impairment(path: Path, *, direction: str, encoded_bytes: int, profile: str,
                      seed: int, require_rebind: bool = False, require_live_reply: bool = False,
                      epoch: int = VOICE_EPOCH) -> ImpairmentReport:
    """Verify netem counters and enforce the directional byte floor."""
    report = json.loads(Path(path).read_text())
    backend = report.get("backend")
    if backend != "linux-netem":
        raise mismatch("backend", "linux-netem", backend, "unsupported impairment backend")
    wire_mod.verify_pids(report.get("pids"), {"caller", "agent"})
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
    wire_mod.verify_phase_schedule(phases, label=f"impairment step for {profile}")
    policy = scenario_policy(profile)
    if "blackout_ms" in policy:
        if [phase.get("loss_by_direction") for phase in phases] != [dict(up=loss, down=loss) for loss in (1, 0)]:
            raise ValueError("missing bidirectional blackout or restoration")
        if "start_offsets_ms" in policy:
            verify_offset_schedule(report, phases, policy, seed)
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
    graded = graded_outages(profile, epoch)
    least = int(require_rebind and not graded)
    if type(rebinds) is not int or rebinds < least:
        raise mismatch("rebinds", f">= {least}", rebinds, "missing live rebind transition")
    if require_rebind and graded:
        verify_rebind(report)
    share = unsent_share(report.get("blackout"), encoded_bytes) if require_live_reply else None
    return ImpairmentReport(backend, profile, seed, direction, encoded_bytes, impaired, True, rebinds, report, share)


def write_impairment_report(path: Path, report: ImpairmentReport) -> None:
    """Write one validated, unified impairment report atomically."""
    path = Path(path)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(report.as_dict(), indent=2, sort_keys=True) + "\n")
    temporary.replace(path)
