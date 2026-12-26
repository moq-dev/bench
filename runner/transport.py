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
from .netns import now
from .supervisor import launch

ROLES = {"impaired": (netns.IMPAIRED_IP, netns.PEER_IP), "peer": (netns.PEER_IP, netns.IMPAIRED_IP)}
LINKS = {"up": netns.Link("veth-a"), "down": netns.Link("veth-b", "peer")}
PIN = re.compile(r"(?:v?\d+(?:\.\d+){2,3}(?:[-+][\w.+-]+)?|[0-9a-f]{40})")
# MoQ audio-quality's 20 s bind allowance, then a 20 s connection deadline.
STARTUP_MS = 40_000
# The other role must finish draining within the bind allowance too.
DRAIN_MS = 20_000
WIRE_MS = 100


def endpoint(address, ip):
    """Accept only a bound port on the expected end of the impaired veth."""
    host, _, port = str(address).partition(":")
    if host != ip or not port.isascii() or not port.isdecimal() or not 0 < int(port) <= 65535:
        raise ValueError(f"expected media endpoint on {ip}, got {address}")


def merge(cell: Cell, impaired: dict, peer: dict):
    """Combine what each role observed, keeping the hop seen from the impaired end."""
    merged = dict(peer)
    for key, value in impaired.items():
        known = merged.get(key, value)
        if key in ("ice_pair", "hop"):
            merged[key] = value
        elif isinstance(known, dict) and isinstance(value, dict):
            if any(known.get(name, item) != item for name, item in value.items()):
                raise ValueError(f"roles disagree on {key}")
            merged[key] = {**known, **value}
        elif known != value:
            raise ValueError(f"roles disagree on {key}")
        else:
            merged[key] = value
    if ROWS[cell.adapter].topology == "p2p":
        near, far = impaired.get("ice_pair"), peer.get("ice_pair")
        if not near or not far or near != {"local": far.get("remote"), "remote": far.get("local")}:
            raise ValueError("roles selected different ICE pairs")
    return {**merged, "peer": peer}


def wire_sample(reading, origin):
    """Cumulative bytes and drops, instantaneous queued bytes, from the same tc reads."""
    sample = dict(time_ms=reading["time_ms"] - origin)
    for direction in LINKS:
        queues = reading[direction]["qdiscs"]
        sample[direction] = dict(bytes=queues[0]["bytes"], backlog=queues[0]["backlog"],
                                 drops=queues[0]["drops"])
    return sample


def verify_wire(cell, report, path):
    """Require monotonic counters and timely samples at scored boundaries."""
    begin = round(1000 * POLICY["warmup_s"])
    end = begin + round(1000 * POLICY["duration_s"][cell.scenario])
    boundaries = {due: wire_sample(reading, report["origin_ms"])
                  for due, reading in zip((begin, end), report["scored"])}
    previous = None
    samples = [json.loads(line) for line in path.read_text().splitlines()]
    for sample in samples:
        at = sample.get("time_ms")
        if type(at) not in (int, float) or (previous and at <= previous["time_ms"]):
            raise ValueError("wire series is not monotonic")
        if previous and at - previous["time_ms"] > WIRE_MS + netns.STEP_LATE_MS:
            raise ValueError("wire series has an excessive gap")
        for direction in LINKS:
            counters = sample[direction]
            for key in ("bytes", "backlog", "drops"):
                value = counters[key]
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


def verify(cell: Cell, seed: int, manifest: dict, report: dict, timestamps: dict, wire: Path):
    """Cross-check the negotiated path, clocks and media counters with the kernel."""
    row = ROWS[cell.adapter]
    expected = dict(adapter=cell.adapter, mode=cell.mode, transport=row.transport,
                    topology=row.topology, video_codec="h264", audio_codec="opus")
    for key, value in expected.items():
        if manifest.get(key) != value:
            raise ValueError(f"expected {key}={value}")
    for key in ("encoder", "decoder"):
        name = manifest.get(key)
        if not isinstance(name, str) or name.strip().lower() in ("", "unknown", "n/a"):
            raise ValueError(f"missing {key} backend")
    versions = manifest.get("versions")
    for component in row.components:
        pin = versions.get(component) if isinstance(versions, dict) else None
        if not isinstance(pin, str) or not PIN.fullmatch(pin):
            raise ValueError(f"missing pin for {component}")
        if component in ("moq", "moq-relay") and pin != MOQ_REV:
            raise ValueError(f"wrong {component} revision")
    cpu = simulcast.verify(cell, manifest)
    if row.transport == "webrtc-udp":
        reported = manifest.get("cpu_limited_pct")
        if not simulcast.number(reported) or reported != cpu:
            raise ValueError(f"cpu_limited_pct {reported} does not match observed durations ({cpu}%)")
        if cpu > 2:
            raise ValueError(f"CPU limitation exceeds 2%: {cpu}%")

    hop = manifest.get("ice_pair" if row.transport == "webrtc-udp" else "hop")
    if not isinstance(hop, dict):
        raise ValueError("missing selected media hop")
    endpoint(hop.get("remote"), netns.PEER_IP)
    if row.transport != "webtransport" or "local" in hop:
        endpoint(hop.get("local"), netns.IMPAIRED_IP)

    min_req, max_req = cell.latency_budget
    budget = manifest.get("latency_budget")
    if min_req is not None or max_req is not None or budget is not None:
        if not isinstance(budget, dict):
            raise ValueError("missing latency_budget observations")
        if budget.get("requested_min_ms") != min_req or budget.get("requested_max_ms") != max_req:
            raise ValueError("latency_budget requested bounds do not match cell")
        applied_min = budget.get("applied_min_ms")
        applied_max = budget.get("applied_max_ms")
        for label, value, allowed in (("applied_min_ms", applied_min, row.can_floor_min),
                                      ("applied_max_ms", applied_max, row.can_cap_max)):
            if value is not None:
                if type(value) is not int or value < 0:
                    raise ValueError(f"invalid latency_budget.{label}")
                if not allowed:
                    raise ValueError(f"{cell.adapter} cannot enforce {label}")
        if applied_min is not None and applied_max is not None and applied_min > applied_max:
            raise ValueError("latency_budget applied_min_ms exceeds applied_max_ms")

    profile = tomllib.loads(cell.profile(seed))
    if report.get("backend") != "linux-netem":
        raise ValueError("unsupported impairment backend")
    if report.get("profile") != profile["name"] or type(report.get("seed")) is not int or report["seed"] != seed:
        raise ValueError("wrong impairment profile or seed")
    for direction in LINKS:
        count = report.get(direction, {}).get("bytes")
        if type(count) is not int or count <= 0:
            raise ValueError(f"missing impaired traffic on {direction}")
        # The kernel's own account of the seed it draws loss and jitter from.
        if report["snapshots"][-1][direction]["qdiscs"][1]["options"].get("seed") != seed:
            raise ValueError(f"netem is not seeded with {seed} on {direction}")
    if timestamps.get("origin_ms") != report.get("origin_ms"):
        raise ValueError("timestamps.json and origin.json disagree on origin_ms")
    schedule = [(direction, round(at), rate) for at, direction, rate in transitions(profile)]
    if [(step["direction"], step["at_ms"], step["bits_per_second"]) for step in report["steps"]] != schedule:
        raise ValueError("missing impairment steps")
    begin = report["origin_ms"] + 1000 * POLICY["warmup_s"]
    if any(step["scheduled_ms"] != begin + step["at_ms"] or not netns.on_schedule(step["scheduled_ms"], step["applied_ms"])
           for step in report["steps"]):
        raise ValueError("impairment step applied off schedule")
    encoded = manifest.get("encoded_bytes", {}).get(cell.direction)
    crossed = report[cell.direction]["bytes"]
    if type(encoded) is not int or encoded <= 0 or 2 * crossed < encoded:
        raise ValueError(f"invalid or bypassed {cell.direction} media")
    counts = scored(cell, report)
    verify_wire(cell, report, wire)
    return dict(direction=cell.direction, encoded_bytes=encoded, impaired_bytes=crossed, byte_floor=True, **counts)


def scored(cell: Cell, report: dict):
    """Count what entered the impaired link during the scored seconds, from the kernel's raw counters.

    What waits in the link's queue when the warmup ends belongs to the warmup, and what waits there
    when the clip ends belongs to the score. Neither a long queue nor a slow exit changes the count.
    """
    begin = report["origin_ms"] + 1000 * POLICY["warmup_s"]
    first, last = report["scored"]
    for reading, due in ((first, begin), (last, begin + 1000 * POLICY["duration_s"][cell.scenario])):
        if not netns.on_schedule(due, reading["time_ms"]):
            raise ValueError("scored seconds read off schedule")
    # The outermost queue's backlog includes the queues inside it.
    before, after = (queue["bytes"] + queue["backlog"] for queue in (
        reading[cell.direction]["qdiscs"][0] for reading in (first, last)))
    if after <= before:
        raise ValueError(f"no {cell.direction} traffic during the scored seconds")
    return dict(scored_bytes=after - before, scored_ms=last["time_ms"] - first["time_ms"])


def capture(cell: Cell, seed: int, source: Path, work: Path):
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
        launch(command, source, evidence, POLICY["min_idle_pct"])
    manifest = merge(cell, *(json.loads((work / f"{role}.json").read_text()) for role in ROLES))
    report = json.loads((work / "impairment.json").read_text())
    report["verdict"] = verify(cell, seed, manifest, report, json.loads((work / "timestamps.json").read_text()),
                               evidence / "wire_series.jsonl")
    shown = presentation.present(cell, seed, manifest, work)
    for name, value in (("adapter.json", manifest), ("impairment.report.json", report), ("presentation.json", shown)):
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


def supervise(executable: str, mode: str, warmup_s: float, scored_s: float, source: Path, work: Path, control: Path,
              min_latency_ms: int | None = None, max_latency_ms: int | None = None):
    """Impair the veth and run both roles across it, inside the new namespaces."""
    netns.check_support()
    netns.setup("peer", LINKS["up"].interface, LINKS["down"].interface)
    profile = tomllib.loads((work / "evidence/profile.toml").read_text())
    if profile.keys() - {"name", "seed", "shared", *LINKS} or profile["shared"] is not True:
        raise ValueError("unsupported impairment profile")
    for direction, link in LINKS.items():
        netns.impair(link, profile.get(direction, {}), profile["seed"])

    def snapshot():
        return dict(time_ms=now(), **{direction: link.counters() for direction, link in LINKS.items()})

    def reading():
        """Read the queues through the open tc alone, which takes under 1 ms and starts no process."""
        queues = {direction: dict(qdiscs=link.batch()[0]) for direction, link in LINKS.items()}
        return dict(time_ms=now(), **queues)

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

    # Read the counters as the warmup ends and as the clip does. No adapter is told of either.
    begin = round(1000 * warmup_s)
    end = begin + round(1000 * scored_s)
    pending = transitions(profile)
    snapshots, readings = [snapshot()], []
    steps, origin, drained = [], None, math.inf
    started = now()
    sample_ms = 0
    with (netns.process(command("peer")) as peer, netns.process(command("impaired")) as impaired,
          (work / "evidence/wire_series.jsonl").open("w") as wire):
        for running in netns.watch(peer, impaired):
            if origin is None:
                origin = read_origin(control, started)
                if origin is None and now() > started + STARTUP_MS:
                    raise TimeoutError("adapter did not start frame 0")
            if not running:
                break
            if len(running) == 1:
                drained = min(drained, now() + DRAIN_MS)
                if now() > drained:
                    raise TimeoutError("one adapter role outlived the other")
            if origin is None:
                continue
            if pending and now() >= origin + begin + pending[0][0]:
                at, direction, rate = pending.pop(0)
                netns.step(LINKS[direction], profile[direction], rate, profile["seed"])
                steps.append(dict(direction=direction, at_ms=round(at), bits_per_second=rate,
                                  scheduled_ms=origin + begin + at, applied_ms=now()))
                snapshots.append(snapshot())
                if sent(*snapshots[-2:], direction) <= 0:
                    raise ValueError(f"no {direction} traffic before the step at {at / 1000:g}s")
            # Keep sampling until both scored boundaries have a reading, even
            # when a late wakeup moved the nominal interval beyond the boundary.
            if (sample_ms <= end or len(readings) < 2) and now() >= origin + min(sample_ms, end):
                sample = reading()
                row = wire_sample(sample, origin)
                print(json.dumps(row), file=wire)
                interval = int(row["time_ms"] // WIRE_MS) * WIRE_MS
                if len(readings) < 2 and row["time_ms"] >= (begin, end)[len(readings)]:
                    readings.append(sample)
                sample_ms = interval + WIRE_MS
    if origin is None:
        raise ValueError("missing origin.json")
    missing = len(pending) + 2 - len(readings)
    if missing:
        raise ValueError(f"adapter exited before {missing} steps or readings")
    snapshots.append(snapshot())
    if steps and sent(*snapshots[-2:], steps[-1]["direction"]) <= 0:
        raise ValueError("no traffic after the last impairment step")
    totals = {direction: dict(bytes=sent(snapshots[0], snapshots[-1], direction)) for direction in LINKS}
    report = dict(backend="linux-netem", profile=profile["name"], seed=profile["seed"], warmup_s=warmup_s,
                  origin_ms=origin, **totals, steps=steps, snapshots=snapshots, scored=readings)
    (work / "impairment.json").write_text(json.dumps(report))


if __name__ == "__main__":
    opt = lambda s: int(s) if s else None
    extras = [opt(arg) for arg in sys.argv[8:10]]
    supervise(*sys.argv[1:3], *map(float, sys.argv[3:5]), *map(Path, sys.argv[5:8]), *extras)
