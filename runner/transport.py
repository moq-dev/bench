"""Two-namespace capture and the evidence checked before grading."""

import json
import math
import re
import sys
import tempfile
import tomllib
from pathlib import Path

from . import netns, presentation, simulcast
from .matrix import MOQ_REV, POLICY, ROOT, ROWS, Cell
from .netns import mismatch, now
from .supervisor import launch

ROLES = {"impaired": (netns.IMPAIRED_IP, netns.PEER_IP), "peer": (netns.PEER_IP, netns.IMPAIRED_IP)}
LINKS = {"up": netns.Link("veth-a"), "down": netns.Link("veth-b", "peer")}
PIN = re.compile(r"(?:v?\d+(?:\.\d+){2,3}(?:[-+][\w.+-]+)?|[0-9a-f]{40})")
# MoQ audio-quality's 20 s bind allowance, then a 20 s connection deadline.
STARTUP_MS = 40_000
# The other role must finish draining within the bind allowance too.
DRAIN_MS = 20_000
WIRE_MS = 100
# A single missed sample is invalid. Keep this tied to the sampling cadence,
# rather than the much wider impairment-step lateness allowance.
WIRE_GAP_MS = 150


def endpoint(address, ip):
    """Accept only a bound port on the expected end of the impaired veth."""
    host, _, port = str(address).partition(":")
    if host != ip or not port.isascii() or not port.isdecimal() or not 0 < int(port) <= 65535:
        raise mismatch("endpoint", ip, address, "expected media endpoint on veth")


def merge(cell: Cell, impaired: dict, peer: dict):
    """Combine what each role observed, keeping the hop seen from the impaired end."""
    merged = dict(peer)
    for key, value in impaired.items():
        known = merged.get(key, value)
        if key in ("ice_pair", "hop"):
            merged[key] = value
        elif isinstance(known, dict) and isinstance(value, dict):
            if any(known.get(name, item) != item for name, item in value.items()):
                raise mismatch(key, known, value, "roles disagree")
            merged[key] = {**known, **value}
        elif known != value:
            raise mismatch(key, known, value, "roles disagree")
        else:
            merged[key] = value
    if ROWS[cell.adapter].topology == "p2p":
        near, far = impaired.get("ice_pair"), peer.get("ice_pair")
        expected = {"local": far.get("remote"), "remote": far.get("local")} if isinstance(far, dict) else None
        if not near or not far or near != expected:
            raise mismatch("ice_pair", expected, near, "roles selected different ICE pairs")
    return {**merged, "peer": peer}


def wire_sample(reading, origin):
    """Cumulative bytes and drops, instantaneous queued bytes, from the same tc reads."""
    sample = dict(time_ms=reading["time_ms"] - origin)
    for direction in LINKS:
        queue = reading[direction]["qdiscs"][0]
        sample[direction] = dict(bytes=queue.get("bytes", 0), backlog=queue.get("backlog", 0), drops=queue.get("drops", 0))
    return sample


def verify_wire(cell, report, path):
    """Require monotonic 100 ms link samples and exact score-boundary readings."""
    begin = round(1000 * POLICY["warmup_s"])
    end = begin + round(1000 * POLICY["duration_s"][cell.scenario])
    boundaries = {due: wire_sample(reading, report["origin_ms"])
                  for due, reading in zip((begin, end), report["scored"])}
    previous = None
    samples = [json.loads(line) for line in path.read_text().splitlines()]
    if not samples:
        raise ValueError("wire series is empty")
    for sample in samples:
        at = sample.get("time_ms")
        if type(at) not in (int, float) or (previous and at <= previous["time_ms"]):
            raise ValueError("wire series is not monotonic")
        if previous and at - previous["time_ms"] > WIRE_GAP_MS:
            raise ValueError("wire series has an excessive gap")
        for direction in LINKS:
            counters = sample.get(direction, {})
            for key in ("bytes", "backlog", "drops"):
                value = counters.get(key)
                if type(value) is not int or value < 0:
                    raise ValueError(f"invalid wire {direction} {key}")
                if previous and key != "backlog" and value < previous[direction][key]:
                    raise ValueError(f"decreasing wire {direction} {key}")
        previous = sample
    for due, boundary in boundaries.items():
        match = next((sample for sample in samples if sample["time_ms"] >= due), None)
        if match is None or match["time_ms"] > due + netns.STEP_LATE_MS:
            raise ValueError(f"wire series has no scored sample near {due} ms")
        if match != boundary:
            raise ValueError("wire series disagrees with scored counters")


@netns.checked
def verify(cell: Cell, seed: int, manifest: dict, report: dict, timestamps: dict, wire: Path | None = None):
    """Cross-check the negotiated path, clocks and media counters with the kernel."""
    row = ROWS[cell.adapter]
    expected = dict(adapter=cell.adapter, mode=cell.mode, transport=row.transport,
                    topology=row.topology, video_codec="h264", audio_codec="opus")
    for key, value in expected.items():
        if manifest.get(key) != value:
            raise mismatch(key, value, manifest.get(key), f"expected {key}={value}")
    for key in ("encoder", "decoder"):
        name = manifest.get(key)
        if not isinstance(name, str) or name.strip().lower() in ("", "unknown", "n/a"):
            raise mismatch(key, "observed backend", name, f"missing {key} backend")
        if re.search(r"va[-_ ]?api|nvdec|nvenc|v4l2|videotoolbox|mediacodec|d3d11|cuda|qsv|dxva|hardware", name, re.I):
            raise mismatch(key, "software backend", name, f"hardware {key} backend")
    profile_id = manifest.get("h264_profile")
    if not isinstance(profile_id, str) or not re.fullmatch(r"[0-9a-f]{6}", profile_id):
        raise mismatch("h264_profile", "six lowercase hex digits", profile_id, "invalid profile-level-id")
    bitrate = manifest.get("audio_bitrate_bps")
    if type(bitrate) is not int or bitrate <= 0:
        raise mismatch("audio_bitrate_bps", "> 0", bitrate, "invalid audio bitrate")
    if "opus_mode" not in manifest or manifest["opus_mode"] not in (None, "voip", "audio"):
        raise mismatch("opus_mode", "null, voip or audio", manifest.get("opus_mode", "missing"), "invalid Opus mode")
    versions = manifest.get("versions")
    for component in row.components:
        pin = versions.get(component) if isinstance(versions, dict) else None
        if not isinstance(pin, str) or not PIN.fullmatch(pin):
            raise mismatch(f"versions.{component}", "version or commit", pin, f"missing pin for {component}")
        if component in ("moq", "moq-relay") and pin != MOQ_REV:
            raise mismatch(f"versions.{component}", MOQ_REV, pin, f"wrong {component} revision")
    cpu = simulcast.verify(cell, manifest)
    if row.transport == "webrtc-udp":
        reported = manifest.get("cpu_limited_pct")
        if not simulcast.number(reported) or reported != cpu:
            raise mismatch("cpu_limited_pct", cpu, reported, "CPU limitation does not match observed durations")
        if cpu > 2:
            raise mismatch("cpu_limited_pct", "<= 2", cpu, "CPU limitation exceeds 2%")
    netns.verify_server(row.topology, manifest.get("peer", {}))

    hop = manifest.get("ice_pair" if row.transport == "webrtc-udp" else "hop")
    if not isinstance(hop, dict):
        raise mismatch("hop", "selected address pair", hop, "missing selected media hop")
    endpoint(hop.get("remote"), netns.PEER_IP)
    if row.transport != "webtransport" or "local" in hop:
        endpoint(hop.get("local"), netns.IMPAIRED_IP)

    min_req, max_req = cell.latency_budget
    budget = manifest.get("latency_budget")
    if min_req is not None or max_req is not None or budget is not None:
        if not isinstance(budget, dict):
            raise mismatch("latency_budget", (min_req, max_req), budget, "missing latency_budget observations")
        if budget.get("requested_min_ms") != min_req or budget.get("requested_max_ms") != max_req:
            raise mismatch("latency_budget", (min_req, max_req), budget, "requested bounds do not match cell")
        applied_min = budget.get("applied_min_ms")
        applied_max = budget.get("applied_max_ms")
        for label, value, allowed in (("applied_min_ms", applied_min, row.can_floor_min),
                                      ("applied_max_ms", applied_max, row.can_cap_max)):
            if value is not None:
                if type(value) is not int or value < 0:
                    raise mismatch(f"latency_budget.{label}", "non-negative integer", value, "invalid latency_budget")
                if not allowed:
                    raise mismatch(label, None, value, f"{cell.adapter} cannot enforce {label}")
        if applied_min is not None and applied_max is not None and applied_min > applied_max:
            raise mismatch("applied_min_ms", f"<= {applied_max}", applied_min, "floor exceeds ceiling")

    profile = tomllib.loads(cell.profile(seed))
    if report.get("backend") != "linux-netem":
        raise mismatch("backend", "linux-netem", report.get("backend"), "unsupported impairment backend")
    netns.verify_pids(report.get("pids"), {"impaired", "peer"})
    if report.get("profile") != profile["name"] or type(report.get("seed")) is not int or report["seed"] != seed:
        raise mismatch("profile/seed", (profile["name"], seed), (report.get("profile"), report.get("seed")),
                       "wrong impairment profile or seed")
    for direction in LINKS:
        count = report.get(direction, {}).get("bytes")
        if type(count) is not int or count <= 0:
            raise mismatch(f"{direction}.bytes", "> 0", count, "missing impaired traffic")
        # The kernel's own account of the seed it draws loss and jitter from.
        observed = report["snapshots"][-1][direction]["qdiscs"][1]["options"].get("seed")
        expected_seed = netns.netem_seed(seed, profile["name"], direction)
        if observed != expected_seed:
            raise mismatch(f"{direction}.seed", expected_seed, observed, "wrong netem seed")
    if timestamps.get("origin_ms") != report.get("origin_ms"):
        raise mismatch("origin_ms", report.get("origin_ms"), timestamps.get("origin_ms"), "clocks disagree on origin_ms")
    schedule = [(direction, round(at), rate) for at, direction, rate in transitions(profile)]
    observed = [(step["direction"], step["at_ms"], step["bits_per_second"]) for step in report["steps"]]
    if observed != schedule:
        raise mismatch("steps", schedule, observed, "missing impairment steps")
    for i, step in enumerate(report["steps"]):
        netns.check_schedule(f"impairment step {i}", step.get("scheduled_ms"), step.get("applied_ms"), netns.STEP_LATE_MS)
    encoded = manifest.get("encoded_bytes", {}).get(cell.direction)
    crossed = report[cell.direction]["bytes"]
    if type(encoded) is not int or encoded <= 0 or 2 * crossed < encoded:
        raise mismatch(f"encoded_bytes.{cell.direction}", f"0 < bytes <= {2 * crossed}", encoded, "invalid or bypassed media")
    counts = scored(cell, report)
    if wire is not None:
        verify_wire(cell, report, wire)
    return dict(direction=cell.direction, encoded_bytes=encoded, impaired_bytes=crossed, byte_floor=True, **counts)


def scored(cell: Cell, report: dict):
    """Count offered and post-drop wire bytes from the kernel's raw counters.

    What waits in the link's queue when the warmup ends belongs to the warmup, and what waits there
    when the clip ends belongs to the score. Neither a long queue nor a slow exit changes the count.
    """
    begin = report["origin_ms"] + 1000 * POLICY["warmup_s"]
    first, last = report["scored"]
    for reading, due in ((first, begin), (last, begin + 1000 * POLICY["duration_s"][cell.scenario])):
        netns.check_schedule("scored seconds read", due, reading.get("time_ms"), netns.STEP_LATE_MS)
    # The outermost queue's backlog includes the queues inside it.
    before, after = (queue["bytes"] + queue["backlog"] for queue in (
        reading[cell.direction]["qdiscs"][0] for reading in (first, last)))
    if after <= before:
        raise mismatch("scored_bytes", "> 0", after - before, f"no {cell.direction} traffic during the scored seconds")
    offered = {}
    for direction in LINKS:
        start, end = (netns.offered(reading[direction]["filters"])["bytes"] for reading in (first, last))
        if type(start) is not int or type(end) is not int or not 0 <= start <= end:
            raise mismatch(f"{direction}.offered_bytes", "non-decreasing integer counters", (start, end), "invalid offered bytes")
        offered[direction] = end - start
    delivered = after - before
    # tc_fill_qdisc reads are not locked with the filter read. A packet can be
    # visible in the queue before the preceding filter snapshot, so tolerate one
    # wire frame of apparent offered-byte shortfall while retaining raw counters.
    if offered[cell.direction] < delivered and delivered - offered[cell.direction] > netns.FRAME:
        raise mismatch("offered_bytes", f">= scored_bytes - {netns.FRAME}", offered[cell.direction],
                       "offered bytes trail delivered bytes by more than one wire frame")
    return dict(scored_bytes=delivered, offered_bytes=offered[cell.direction], scored_ms=last["time_ms"] - first["time_ms"])


def capture(cell: Cell, seed: int, source: Path, work: Path, *, keep_failed=False):
    """Measure a fresh pair of adapter roles and return their validated version pins."""
    evidence = work / "evidence"
    evidence.mkdir()
    (evidence / "profile.toml").write_text(cell.profile(seed))
    # A Unix socket path holds about 100 bytes, so stay out of the output tree.
    min_ms, max_ms = cell.latency_budget
    with tempfile.TemporaryDirectory(prefix="moq-bench-") as control:
        command = [*netns.UNSHARE, sys.executable, "-m", "runner.transport",
                   ROOT / "adapters" / cell.adapter / "run", cell.mode, str(POLICY["warmup_s"]),
                   str(POLICY["duration_s"][cell.scenario]), source, work, control,
                   "" if min_ms is None else str(min_ms), "" if max_ms is None else str(max_ms)]
        launch(command, source, evidence, POLICY["min_idle_pct"], keep_failed=keep_failed)
    try:
        manifest = merge(cell, *(json.loads((work / f"{role}.json").read_text()) for role in ROLES))
    except ValueError as error:
        raise ValueError(f"cell={cell.path} seed={seed} {error}") from error
    (evidence / "adapter.json").write_text(json.dumps(manifest, indent=2) + "\n")
    report = json.loads((work / "impairment.json").read_text())
    report["verdict"] = verify(cell, seed, manifest, report, json.loads((work / "timestamps.json").read_text()),
                               evidence / "wire_series.jsonl")
    shown = presentation.present(cell, seed, manifest, work)
    for name, value in (("impairment.report.json", report), ("presentation.json", shown)):
        (evidence / name).write_text(json.dumps(value, indent=2) + "\n")
    return manifest["versions"]


def transitions(profile):
    """List every step as (milliseconds after the warmup, direction, rate) in order."""
    return sorted((netns.duration(step["at"]) * 1000, direction, step["bits_per_second"])
                  for direction in LINKS for step in profile.get(direction, {}).get("steps", ()))


def read_origin(control: Path, started: float):
    """Return when the sending role began frame 0, once it has."""
    try:
        text = (control / "origin.json").read_text()
    except FileNotFoundError:
        return None
    origin = json.loads(text)["origin_ms"]
    if not netns.on_clock(origin, started):
        raise ValueError(f"origin.json is not on the capture's monotonic clock: {origin}")
    return origin



def reading(start):
    """Bracket queue and pre-drop egress counters in one open-tc batch.

    The unlocked tc_fill_qdisc reads can expose at most one wire frame
    (netns.FRAME bytes) on the opposite side of the bracket. scored()
    preserves both raw counters and allows only that bounded shortfall.
    """
    result = {}
    for direction, link in LINKS.items():
        if start:
            filters, queues = link.batch(link.egress)
        else:
            queues, filters, _ = link.batch(("qdisc", "show", "dev", link.interface), link.egress)
        result[direction] = dict(qdiscs=queues, filters=filters)
    return dict(time_ms=now(), **result)

def supervise(executable: str, mode: str, warmup_s: float, scored_s: float, source: Path, work: Path, control: Path,
              min_latency_ms: int | None = None, max_latency_ms: int | None = None):
    """Impair the veth and run both roles across it, inside the new namespaces."""
    netns.check_support()
    netns.setup("peer", LINKS["up"].interface, LINKS["down"].interface)
    profile = tomllib.loads((work / "evidence/profile.toml").read_text())
    if profile.keys() - {"name", "seed", "shared", *LINKS} or profile["shared"] is not True:
        raise ValueError("unsupported impairment profile")
    for direction, link in LINKS.items():
        netns.impair(link, profile.get(direction, {}), netns.netem_seed(profile["seed"], profile["name"], direction))
        link.count_egress()

    def snapshot():
        return dict(time_ms=now(), **{direction: link.counters() for direction, link in LINKS.items()})

    def sent(before, after, direction):
        """Count what left the queue and the interface since an earlier snapshot."""
        first, last = before[direction], after[direction]
        return min(last["qdiscs"][0]["bytes"] - first["qdiscs"][0]["bytes"],
                   last["link"]["stats64"]["tx"]["bytes"] - first["link"]["stats64"]["tx"]["bytes"])

    def command(role):
        local, remote = ROLES[role]
        args = [executable, "--role", role, "--mode", mode, "--local-ip", local, "--peer-ip", remote,
                "--control-dir", control, "--manifest-out", work / f"{role}.json"]
        if min_latency_ms is not None:
            args += ["--min-latency-ms", str(min_latency_ms)]
        if max_latency_ms is not None:
            args += ["--max-latency-ms", str(max_latency_ms)]
        if (role == "impaired") == (mode == "sender"):
            args += ["--input-video", source / "video.y4m", "--input-audio", source / "audio.wav"]
        else:
            args += ["--output-video", work / "video.y4m", "--output-audio", work / "audio.wav",
                     "--timestamps-out", work / "timestamps.json"]
        return args if role == "impaired" else ["ip", "netns", "exec", "peer", *args]

    # Read counters every 100 ms from frame zero through the scored end. No adapter is told of either.
    begin = round(1000 * warmup_s)
    end_ms = begin + round(1000 * scored_s)
    pending = transitions(profile)
    snapshots, readings = [snapshot()], []
    steps, origin, drained = [], None, math.inf
    started = now()
    sample_ms = 0
    changed = set()
    with (netns.process(command("peer")) as peer, netns.process(command("impaired")) as impaired,
          (work / "evidence/wire_series.jsonl").open("w") as wire):
        for running in netns.watch(peer, impaired):
            if origin is None:
                origin = read_origin(control, started)
                if origin is None and now() > started + STARTUP_MS:
                    raise TimeoutError("adapter did not start frame 0")
            stopped = not running
            if len(running) == 1:
                drained = min(drained, now() + DRAIN_MS)
                if now() > drained:
                    raise TimeoutError("one adapter role outlived the other")
            if origin is None:
                continue
            while pending and now() >= origin + begin + pending[0][0]:
                at, direction, rate = pending.pop(0)
                scheduled = origin + begin + at
                if not steps or steps[-1]["scheduled_ms"] != scheduled:
                    before = snapshots[-1]
                    changed.clear()
                if direction in changed:
                    raise ValueError(f"simultaneous {direction} steps at {at / 1000:g}s")
                changed.add(direction)
                netns.step(LINKS[direction], profile[direction], rate, netns.netem_seed(profile["seed"], profile["name"], direction))
                steps.append(dict(direction=direction, at_ms=round(at), bits_per_second=rate,
                                  scheduled_ms=scheduled, applied_ms=now()))
                snapshots.append(snapshot())
                if sent(before, snapshots[-1], direction) <= 0:
                    raise ValueError(f"no {direction} traffic before the step at {at / 1000:g}s")
            if sample_ms <= end_ms and now() >= origin + sample_ms:
                sample = reading(start=not readings)
                row = wire_sample(sample, origin)
                print(json.dumps(row), file=wire)
                if len(readings) < 2 and row["time_ms"] >= (begin, end_ms)[len(readings)]:
                    readings.append(sample)
                sample_ms = (int(row["time_ms"] // WIRE_MS) + 1) * WIRE_MS
            if stopped:
                break
    if origin is None:
        raise ValueError("missing origin.json")
    missing = len(pending) + 2 - len(readings)
    if missing:
        raise ValueError(f"adapter exited before {missing} steps or readings")
    snapshots.append(snapshot())
    for direction in {step["direction"] for step in steps}:
        if sent(*snapshots[-2:], direction) <= 0:
            raise ValueError(f"no traffic after the last impairment step on {direction}")
    totals = {direction: dict(bytes=sent(snapshots[0], snapshots[-1], direction)) for direction in LINKS}
    report = dict(backend="linux-netem", profile=profile["name"], seed=profile["seed"], warmup_s=warmup_s,
                  pids=dict(impaired=impaired.pid, peer=peer.pid),
                  origin_ms=origin, **totals, steps=steps, snapshots=snapshots, scored=readings)
    (work / "impairment.json").write_text(json.dumps(report))

if __name__ == "__main__":
    opt = lambda s: int(s) if s else None
    extras = [opt(arg) for arg in sys.argv[8:10]]
    supervise(*sys.argv[1:3], *map(float, sys.argv[3:5]), *map(Path, sys.argv[5:8]), *extras)
