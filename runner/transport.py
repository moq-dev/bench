"""Two-namespace capture and the evidence checked before grading."""

import json
import os
import re
import sys
import tempfile
import tomllib
from contextlib import ExitStack
from pathlib import Path

from . import netns, flows, cross_traffic, wire as wire_mod, presentation, simulcast
from .matrix import MOQ_REV, POLICY, ROOT, ROWS, SEEDS, Cell
from .netns import mismatch, now, verify_backend
from .common import PIN
from .supervisor import clean_env, launch

ROLES = {"impaired": (netns.IMPAIRED_IP, netns.PEER_IP), "peer": (netns.PEER_IP, netns.IMPAIRED_IP)}
LINKS = {"up": netns.Link("veth-a"), "down": netns.Link("veth-b", "peer")}
WIRE_MS = netns.WIRE_MS
# A single missed sample is invalid. Keep this tied to the sampling cadence,
# rather than the much wider impairment-step lateness allowance.
WIRE_GAP_MS = netns.WIRE_GAP_MS


def endpoint(address, ip):
    """Accept only a bound port on the expected end of the impaired veth."""
    host, _, port = str(address).partition(":")
    if host != ip or not port.isascii() or not port.isdecimal() or not 0 < int(port) <= 65535:
        raise mismatch("endpoint", ip, address, "expected media endpoint on veth")


def move_regular(path: Path, destination: Path, label: str) -> None:
    """Move adapter output only when it is a regular file owned by the role."""
    if path.is_symlink() or not path.is_file():
        raise ValueError(f"missing or symlinked A/V {label}")
    path.rename(destination)


def read_json_regular(path: Path, label: str) -> dict:
    if path.is_symlink() or not path.is_file():
        raise ValueError(f"missing or symlinked {label}")
    value = json.loads(path.read_text())
    if not isinstance(value, dict):
        raise ValueError(f"{label} must be an object")
    return value


SENDER_FIELDS = {"sender", "encoder", "audio_bitrate_bps", "opus_mode", "publisher_reports", "estimates",
                 "quality_limitation_reason", "quality_limitation_durations", "cpu_limited_pct"}
RECEIVER_FIELDS = {"receiver", "decoder", "audio_decoder", "decoded_sizes", "latency_budget", "player", "received_bytes"}
SIMULCAST_FIELDS = {"encodings", "sdp_rids", "sdp_video_codecs", "layers"}
# Each role can report its own share of these.
SPLIT = {"versions", "simulcast", "ladder", "connection", "ends", "audio", "audio_energy", "relay_sessions"}


def verify_role(cell: Cell, role: str, observed: dict):
    """Apply the same ownership rules to a live role and its retained evidence."""
    row = ROWS[cell.adapter]
    expected_transport = row.peer_transport if role == "peer" and row.peer_transport else row.transport
    shared = dict(adapter=cell.adapter, mode=cell.mode, topology=row.topology, transport=expected_transport)
    components = row.peer_components if role == "peer" else row.impaired_components
    bytes_role = "impaired" if cell.mode == "sender" else row.receiver_bytes_role
    if not isinstance(observed, dict):
        raise mismatch(role, "object", observed, f"invalid {role} manifest")
    for key, expected in shared.items():
        if observed.get(key) != expected:
            raise mismatch(f"{role}.{key}", expected, observed.get(key), "roles must match cell")
    pins = observed.get("versions")
    if not isinstance(pins, dict) or pins.keys() != set(components) or not all(pins.values()):
        raise mismatch(f"{role}.versions", sorted(components), pins, "wrong set of component pins")
    sending = (role == "impaired") == (cell.mode == "sender")
    forbidden = {"synthetic", "peer"} | (RECEIVER_FIELDS if sending else SENDER_FIELDS)
    if role != "peer" or row.topology not in ("relay", "sfu", "playback-relay"):
        forbidden.add("server_pid")
    if role != "peer" or row.transport != "websocket-tcp":
        forbidden.add("relay_sessions")
    if role != bytes_role:
        forbidden.add("encoded_bytes")
    if wrong := forbidden.intersection(observed):
        raise mismatch(role, "owned fields", sorted(wrong), f"{role} cannot report these fields")
    required = {"encoder", "audio_bitrate_bps", "opus_mode"} if sending else {"decoder", "decoded_sizes"}
    if missing := required - observed.keys():
        raise ValueError(f"missing {role} fields {sorted(missing)}")
    layers = SIMULCAST_FIELDS if sending else set()
    if role == "peer":
        layers = layers | {"sfu_rids"}
    if row.topology == "sfu" and layers:
        if simulcast.section(observed, "simulcast").keys() != layers:
            raise ValueError(f"expected {role} simulcast fields {sorted(layers)}")
    elif "simulcast" in observed:
        raise ValueError(f"unexpected {role} simulcast fields")
    if row.topology in ("relay", "playback-relay"):
        rung = "active_renditions" if sending else "catalog_renditions"
        if simulcast.section(observed, "ladder").keys() != {rung}:
            raise ValueError(f"expected {role} ladder.{rung}")
    elif "ladder" in observed:
        raise ValueError(f"unexpected {role} ladder fields")
    if role == bytes_role and simulcast.section(observed, "encoded_bytes").keys() != {cell.direction}:
        raise ValueError(f"expected {role} encoded_bytes.{cell.direction}")
    if role == "peer" and row.transport == "websocket-tcp":
        sessions = observed.get("relay_sessions")
        if not isinstance(sessions, list) or not sessions:
            raise ValueError("expected accepted WebSocket sessions from relay /sessions")
        for session in sessions:
            if not isinstance(session, dict) or session.get("transport") != "websocket":
                raise ValueError("relay /sessions included a non-WebSocket session")


def route_key(row):
    return "ice_pair" if row.transport == "webrtc-udp" else "hop"


def check_ice_pair(row, near, peer):
    if row.topology == "p2p":
        far = peer.get("ice_pair")
        expected = {"local": far.get("remote"), "remote": far.get("local")} if isinstance(far, dict) else None
        if not near or not far or near != expected:
            raise mismatch("ice_pair", expected, near, "roles selected different ICE pairs")


def merge(cell: Cell, impaired: dict, peer: dict):
    """Check ownership before joining evidence, even when duplicate values agree."""
    row = ROWS[cell.adapter]
    path = route_key(row)
    verify_role(cell, "impaired", impaired)
    verify_role(cell, "peer", peer)
    wire_mod.verify_server(row.topology, peer)
    if path not in impaired:
        raise ValueError(f"missing impaired {path}")
    merged = peer | impaired
    # Only split sections may contribute distinct keys. In particular the two
    # codec observations, when present, must agree as complete values.
    duplicate = (peer.keys() & impaired.keys()) - {path}
    if row.topology == "playback-relay":
        duplicate.discard("transport")
    for key in duplicate:
        near, far = impaired[key], peer[key]
        if key in SPLIT:
            if not isinstance(near, dict) or not isinstance(far, dict) or any(
                    near[name] != far[name] for name in near.keys() & far.keys()):
                raise mismatch(key, far, near, "roles disagree")
            merged[key] = far | near
        elif near != far:
            raise mismatch(key, far, near, "roles disagree")
    check_ice_pair(row, impaired[path], peer)
    return {**merged, "peer": peer}


def verify_peer(cell: Cell, manifest: dict):
    """Require the peer's retained observations to be the ones merged into the shared manifest."""
    row = ROWS[cell.adapter]
    peer = manifest.get("peer")
    verify_role(cell, "peer", peer)
    path = route_key(row)
    keys = peer.keys() - {path}
    if row.topology == "playback-relay":
        keys.discard("transport")
    for key in keys:
        far, merged = peer[key], manifest.get(key)
        # merge() joins these by field, so the peer holds only its own share.
        if key in SPLIT and isinstance(far, dict) and isinstance(merged, dict):
            merged = {name: merged.get(name) for name in far}
        if far != merged:
            raise mismatch(f"peer.{key}", merged, far, "roles disagree")
    wire_mod.verify_server(row.topology, peer)


def media_flow(cell, report):
    """Select the flow carrying the clip, not a parallel hedged QUIC dial."""
    paths = flows.media_flows(report.get("flows"), ROWS[cell.adapter].transport, LINKS["up"].interface)
    return flows.primary_flow(paths, cell.direction)


def media_flow_bytes(cell, report):
    """Count all established TCP connections to one HLS endpoint."""
    paths = flows.media_flows(report.get("flows"), ROWS[cell.adapter].transport, LINKS["up"].interface)
    if ROWS[cell.adapter].transport in {"hls-tcp", "ll-hls-tcp"}:
        return sum(flow[cell.direction] for flow in paths)
    return flows.primary_flow(paths, cell.direction)[cell.direction]


def verify_tcp_hop(row, hop, flow):
    """Require the runner's established TCP tuple for every TCP playback arm."""
    if row.transport not in {"websocket-tcp", "hls-tcp", "ll-hls-tcp"}:
        return
    if not isinstance(flow, dict) or flow.get("protocol") != "tcp" or flow.get("established") is not True:
        raise mismatch("hop", "an established TCP tuple", flow, "TCP media did not cross both namespaces")
    expected = {"local": flow.get("local"), "remote": flow.get("remote")}
    endpoint(expected["local"], netns.IMPAIRED_IP)
    endpoint(expected["remote"], netns.PEER_IP)
    if not isinstance(hop, dict) or hop.get("local") != expected["local"] or hop.get("remote") != expected["remote"]:
        raise mismatch("hop", expected, hop, "stack and runner disagree on the TCP media tuple")


def wire_sample(reading, origin):
    """Cumulative bytes and drops, instantaneous queued bytes, from the same tc reads."""
    return wire_mod.qdisc_sample(reading, origin, LINKS)


def verify_wire(cell, report, path):
    """Require monotonic 100 ms link samples and exact score-boundary readings."""
    begin = round(1000 * POLICY["warmup_s"])
    end = begin + round(1000 * POLICY["duration_s"][cell.scenario])
    boundaries = {due: wire_sample(reading, report["origin_ms"])
                  for due, reading in zip((begin, end), report["scored"])}
    wire_mod.verify_wire_series(path, boundaries, LINKS, gap_ms=WIRE_GAP_MS)


def _expected_moq_revision(diagnostic: bool) -> str:
    """Return the revision a runtime MoQ manifest must report.

    The published matrix is locked to the flake lock. Diagnostic runs may use a
    local flake override, whose shell exposes the active revision separately.
    "unpinned" is meaningful only in that diagnostic path.
    """
    if not diagnostic:
        return MOQ_REV
    return os.environ.get("BENCH_MOQ_REVISION") or MOQ_REV


@wire_mod.checked
def verify(cell: Cell, seed: int, manifest: dict, report: dict, timestamps: dict,
           wire: Path | None = None, *, diagnostic: bool = False):
    """Cross-check the negotiated path, clocks and media counters with the kernel."""
    row = ROWS[cell.adapter]
    expected = dict(adapter=cell.adapter, mode=cell.mode, transport=row.transport,
                    topology=row.topology, video_codec="h264", audio_codec="opus")
    for key, value in expected.items():
        if manifest.get(key) != value:
            raise mismatch(key, value, manifest.get(key), f"expected {key}={value}")
    for key in ("encoder", "decoder"):
        verify_backend(key, manifest.get(key))
    if not isinstance(manifest.get("decoded_sizes"), dict):
        raise ValueError("missing decoded_sizes")
    profile_id = manifest.get("h264_profile")
    if not isinstance(profile_id, str) or not re.fullmatch(r"[0-9a-f]{6}", profile_id):
        raise mismatch("h264_profile", "six lowercase hex digits", profile_id, "invalid profile-level-id")
    bitrate = manifest.get("audio_bitrate_bps")
    if type(bitrate) is not int or bitrate <= 0:
        raise mismatch("audio_bitrate_bps", "> 0", bitrate, "invalid audio bitrate")
    if "opus_mode" not in manifest or manifest["opus_mode"] not in (None, "voip", "audio"):
        raise mismatch("opus_mode", "null, voip or audio", manifest.get("opus_mode", "missing"), "invalid Opus mode")
    versions = manifest.get("versions")
    expected_moq = _expected_moq_revision(diagnostic)
    if not isinstance(versions, dict) or versions.keys() != set(row.components):
        raise mismatch("versions", sorted(row.components), versions, "wrong set of component pins")
    for component, pin in versions.items():
        valid_pin = isinstance(pin, str) and (
            PIN.fullmatch(pin)
            or (diagnostic and pin == "unpinned" and component in ("moq", "moq-relay"))
        )
        if not valid_pin:
            raise mismatch(f"versions.{component}", "version or commit", pin, f"missing pin for {component}")
        if component in ("moq", "moq-relay") and pin != expected_moq:
            raise mismatch(f"versions.{component}", expected_moq, pin, f"wrong {component} revision")
    cpu = simulcast.verify(cell, manifest)
    if row.transport == "webrtc-udp":
        reported = manifest.get("cpu_limited_pct")
        if not simulcast.number(reported) or reported != cpu:
            raise mismatch("cpu_limited_pct", cpu, reported, "CPU limitation does not match observed durations")
        if cpu > 2:
            raise mismatch("cpu_limited_pct", "<= 2", cpu, "CPU limitation exceeds 2%")
    verify_peer(cell, manifest)

    hop = manifest.get(route_key(row))
    if not isinstance(hop, dict):
        raise mismatch("hop", "selected address pair", hop, "missing selected media hop")
    endpoint(hop.get("remote"), netns.PEER_IP)
    endpoint(hop.get("local"), netns.IMPAIRED_IP)
    flow = media_flow(cell, report)
    flows.check_pair(hop, flows.flow_pair(flow))
    verify_tcp_hop(row, hop, flow)
    if row.transport == "websocket-tcp":
        expected = {"remote": flow["local"]}
        sessions = manifest.get("relay_sessions", ())
        if not any(session.get("remote") == expected["remote"]
                   for session in sessions if isinstance(session, dict)):
            raise mismatch("relay_sessions", expected, sessions, "relay did not report the accepted WebSocket peer socket")
    check_ice_pair(row, hop, manifest.get("peer", {}))

    min_req, max_req = cell.latency_budget
    budget = manifest.get("latency_budget")
    if min_req is not None or max_req is not None or "latency_budget" in manifest:
        if not isinstance(budget, dict):
            raise mismatch("latency_budget", (min_req, max_req), budget, "missing latency_budget observations")
        floor, cap = row.applied_budget(min_req, max_req)
        expected = dict(requested_min_ms=min_req, requested_max_ms=max_req, applied_min_ms=floor, applied_max_ms=cap)
        for key, bound in expected.items():
            value = budget.get(key, "missing")
            if value != bound or (value is not None and (type(value) is not int or value < 0)):
                reason = f"{cell.adapter} cannot enforce {key}" if bound is None else "latency bound does not match cell"
                raise mismatch(f"latency_budget.{key}", bound, value, reason)
        if floor is not None and cap is not None and floor > cap:
            raise mismatch("applied_min_ms", f"<= {cap}", floor, "floor exceeds ceiling")

    profile = tomllib.loads(cell.profile(seed))
    if report.get("backend") != "linux-netem":
        raise mismatch("backend", "linux-netem", report.get("backend"), "unsupported impairment backend")
    wire_mod.verify_pids(report.get("pids"), {"impaired", "peer"})
    if report.get("profile") != profile["name"] or type(report.get("seed")) is not int or report["seed"] != seed:
        raise mismatch("profile/seed", (profile["name"], seed), (report.get("profile"), report.get("seed")),
                       "wrong impairment profile or seed")
    for direction in LINKS:
        count = report.get(direction, {}).get("bytes")
        if type(count) is not int or count <= 0:
            raise mismatch(f"{direction}.bytes", "> 0", count, "missing impaired traffic")
        # The kernel's own account of the seed it draws loss and jitter from.
        observed = report["snapshots"][-1][direction]["qdiscs"][1]["options"].get("seed")
        expected_seed = netns.netem_seed(profile, direction)
        if observed != expected_seed:
            raise mismatch(f"{direction}.seed", expected_seed, observed, "wrong netem seed")
    if timestamps.get("origin_ms") != report.get("origin_ms"):
        raise mismatch("origin_ms", report.get("origin_ms"), timestamps.get("origin_ms"), "clocks disagree on origin_ms")
    schedule = [(direction, round(at), rate) for at, direction, rate in transitions(profile)]
    observed = [(step["direction"], step["at_ms"], step["bits_per_second"]) for step in report["steps"]]
    if observed != schedule:
        raise mismatch("steps", schedule, observed, "missing impairment steps")
    wire_mod.verify_phase_schedule(report["steps"], timestamp_key="applied_ms", counter_key=None, phase_key=None)
    cross_direction = next((direction for direction in LINKS
                            if cross_traffic.cross_traffic_spec(profile.get(direction, {}))), None)
    if cross_direction is not None:
        evidence = report.get("cross_traffic")
        if not isinstance(evidence, dict):
            raise ValueError("missing cross-traffic evidence")
        cross_traffic.verify_cross_traffic_evidence(evidence, profile[cross_direction], cross_direction)
    elif "cross_traffic" in report:
        raise ValueError("unexpected cross-traffic evidence")
    encoded = manifest.get("encoded_bytes", {}).get(cell.direction)
    crossed = report[cell.direction]["bytes"]
    if type(encoded) is not int or encoded <= 0 or 2 * crossed < encoded:
        raise mismatch(f"encoded_bytes.{cell.direction}", f"0 < bytes <= {2 * crossed}", encoded, "invalid or bypassed media")
    if 2 * media_flow_bytes(cell, report) < encoded:
        raise mismatch("flow bytes", f">= {encoded / 2}", flow, "media bypassed the selected flow")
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
    profile = tomllib.loads(cell.profile(SEEDS[0]))
    cross = cross_traffic.cross_traffic_spec(profile.get(cell.direction, {}))
    if cross is None:
        before, after = (queue["bytes"] + queue["backlog"] for queue in (
            reading[cell.direction]["qdiscs"][0] for reading in (first, last)))
    else:
        # Add the media still queued at each boundary to the far-end ingress
        # counter. This keeps warmup backlog out of the score while counting
        # packets that drain after the score begins.
        def media_score_counter(reading):
            delivered = cross_traffic.cross_traffic_counters(reading, cell.direction)["media_delivered"]["bytes"]
            backlog = reading[cell.direction]["qdiscs"][0].get("backlog", 0)
            if type(backlog) is not int or backlog < 0:
                raise ValueError("invalid media queue backlog")
            return delivered + backlog
        before, after = (media_score_counter(reading) for reading in (first, last))
    if after <= before:
        raise mismatch("scored_bytes", "> 0", after - before, f"no {cell.direction} traffic during the scored seconds")
    offered = {}
    for direction in LINKS:
        start, end = (netns.media_counter(reading[direction].get("egress_filters", reading[direction].get("filters", [])))["bytes"]
                      for reading in (first, last))
        if type(start) is not int or type(end) is not int or not 0 <= start <= end:
            raise mismatch(f"{direction}.offered_bytes", "non-decreasing integer counters", (start, end), "invalid offered bytes")
        offered[direction] = end - start
    delivered = after - before
    if delivered - offered[cell.direction] > netns.FRAME:
        raise mismatch("offered_bytes", f">= scored_bytes - {netns.FRAME}", offered[cell.direction],
                       "offered bytes trail delivered bytes by more than one wire frame")
    return dict(scored_bytes=delivered, offered_bytes=offered[cell.direction], scored_ms=last["time_ms"] - first["time_ms"])


def capture(cell: Cell, seed: int, source: Path, work: Path, *, references=None, keep_failed=False, diagnostic=False):
    """Measure a fresh pair of adapter roles and return their validated version pins."""
    runner_dir = Path(tempfile.mkdtemp(dir=work.parent))
    evidence = work / "evidence"
    min_ms, max_ms = cell.latency_budget
    failed = False
    try:
        (runner_dir / "profile.toml").write_text(cell.profile(seed))
        # Chromium appends org.chromium.Chromium.XXXXXX/SingletonSocket.
        # Even the dev shell's TMPDIR can exceed the Unix socket path limit.
        with tempfile.TemporaryDirectory(dir="/tmp", prefix="moq-bench-") as tmp, ExitStack() as stack:
            control = Path(tmp) / "control"
            control.mkdir()
            environments = {}
            for role in ROLES:
                (work / role).mkdir()
                environments[role] = stack.enter_context(clean_env(Path(tmp) / role))
            config = dict(adapter=cell.adapter, executable=str(ROOT / "adapters" / cell.adapter / "run"), mode=cell.mode,
                          warmup_s=POLICY["warmup_s"], scored_s=POLICY["duration_s"][cell.scenario],
                          source=str(source), work=str(work), control=str(control), environments=environments,
                          min_latency_ms=min_ms, max_latency_ms=max_ms)
            command = [*netns.UNSHARE, "--mount-proc", sys.executable, "-m", "runner.transport"]
            # Protect sibling durations as well as the one played in this capture.
            launch(command, references or source, runner_dir, POLICY["min_idle_pct"], keep_failed=keep_failed,
                   config=config, relay=work / "peer/relay.log")
    except BaseException:
        failed = True
        raise
    finally:
        # Only after namespace teardown, restore the grading and --keep-failed layout.
        try:
            runner_dir.rename(evidence)
        except OSError:
            if not failed:
                raise
            # Preserve the primary adapter or runner error when an adapter left a
            # non-empty evidence directory behind.
            import shutil
            shutil.rmtree(runner_dir, ignore_errors=True)
    receiver = work / ("peer" if cell.mode == "sender" else "impaired")
    for name in ("video.y4m", "audio.wav", "timestamps.json"):
        move_regular(receiver / name, work / name, f"capture output {name}")
    try:
        manifests = []
        for role in ROLES:
            path = work / role / "manifest.json"
            manifests.append(read_json_regular(path, f"{role} manifest.json"))
        manifest = merge(cell, *manifests)
        report = read_json_regular(evidence / "impairment.json", "impairment report")
        if ROWS[cell.adapter].transport != "webrtc-udp":
            pair = flows.flow_pair(media_flow(cell, report))
            flows.check_pair(manifest["hop"], pair)
            manifest["hop"] = pair
    except ValueError as error:
        raise ValueError(f"cell={cell.path} seed={seed} {error}") from error
    (evidence / "adapter.json").write_text(json.dumps(manifest, indent=2) + "\n")
    report["verdict"] = verify(cell, seed, manifest, report, json.loads((work / "timestamps.json").read_text()),
                               evidence / "wire_series.jsonl", diagnostic=diagnostic)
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
    return wire_mod.read_origin(control, started)


def reading(start: bool, *, cross: bool = False):
    """Bracket queue and pre-drop egress counters in one open-tc batch.

    Read the filter first at the start and last at the end. The unlocked
    tc_fill_qdisc can sample bytes and backlog on opposite sides of a dequeue.
    Keep the raw readings. scored() tolerates an apparent shortfall of only
    one wire frame (netns.FRAME, 1,514 bytes).
    """
    result = {}
    for direction, link in LINKS.items():
        if start:
            if cross:
                filters, ingress, queues = link.batch(link.egress, link.ingress)
            else:
                filters, queues = link.batch(link.egress)
        else:
            if cross:
                queues, filters, ingress, _ = link.batch(("qdisc", "show", "dev", link.interface), link.egress, link.ingress)
            else:
                queues, filters, _ = link.batch(("qdisc", "show", "dev", link.interface), link.egress)
        result[direction] = dict(qdiscs=queues, filters=filters)
        if cross:
            result[direction].update(egress_filters=filters, ingress_filters=ingress)
    return dict(time_ms=now(), **result)


def supervise(executable: str, mode: str, warmup_s: float, scored_s: float, source: Path, work: Path, control: Path,
              runner_dir: Path, profile_toml: str, environments: dict, adapter: str,
              min_latency_ms: int | None = None, max_latency_ms: int | None = None):
    """Impair the veth and run both roles across it, inside the new namespaces."""
    supervisor = wire_mod.PhaseSupervisor(LINKS)
    profile = tomllib.loads(profile_toml)
    if profile.keys() - {"name", "seed", "shared", *LINKS} or profile["shared"] is not True:
        raise ValueError("unsupported impairment profile")
    for direction, link in LINKS.items():
        netns.impair(link, profile.get(direction, {}), netns.netem_seed(profile, direction))
    cross_direction = next((direction for direction in LINKS
                            if cross_traffic.cross_traffic_spec(profile.get(direction, {}))), None)
    traffic = (cross_traffic.CrossTraffic(supervisor.namespace, cross_direction, profile[cross_direction], LINKS)
               if cross_direction is not None else None)
    if traffic is not None:
        # Bind the sink before Chromium or the encoder starts. Starting it from
        # the sampler would make a process launch part of the wire timing.
        traffic.bind()
    for link in LINKS.values():
        link.count_egress(cross_traffic=traffic is not None)

    def snapshot():
        return dict(time_ms=now(), **{direction: link.counters(filters=traffic is not None)
                                     for direction, link in LINKS.items()})

    def sent(before, after, direction):
        """Count what left the queue and the interface since an earlier snapshot."""
        first, last = before[direction], after[direction]
        return min(last["qdiscs"][0]["bytes"] - first["qdiscs"][0]["bytes"],
                   last["link"]["stats64"]["tx"]["bytes"] - first["link"]["stats64"]["tx"]["bytes"])

    def command(role):
        local, remote = ROLES[role]
        output = work / role
        args = [executable, "--role", role, "--mode", mode, "--local-ip", local, "--peer-ip", remote,
                "--control-dir", control, "--manifest-out", output / "manifest.json"]
        if min_latency_ms is not None:
            args += ["--min-latency-ms", str(min_latency_ms)]
        if max_latency_ms is not None:
            args += ["--max-latency-ms", str(max_latency_ms)]
        if role == "impaired" and row.transport in {"websocket-tcp", "hls-tcp", "ll-hls-tcp"}:
            args += ["--transport", row.transport]
        if (role == "impaired") == (mode == "sender"):
            args += ["--input-video", source / "video.y4m", "--input-audio", source / "audio.wav"]
        else:
            args += ["--output-video", output / "video.y4m", "--output-audio", output / "audio.wav",
                     "--timestamps-out", output / "timestamps.json"]
        return args

    # Read counters every 100 ms from frame zero through the scored end. No adapter is told of either.
    begin = round(1000 * warmup_s)
    end_ms = begin + round(1000 * scored_s)
    events = transitions(profile)
    snapshots, readings, steps = [snapshot()], [], []
    sample_ms = 0
    changed = set()
    before = snapshots[0]

    def apply(phase, due):
        nonlocal before
        at, direction, rate = events[phase]
        if not phase or events[phase - 1][0] != at:
            before = snapshots[-1]
            changed.clear()
        if direction in changed:
            raise ValueError(f"simultaneous {direction} steps at {at / 1000:g}s")
        changed.add(direction)
        netns.step(LINKS[direction], profile[direction], rate, netns.netem_seed(profile, direction))
        steps.append(dict(direction=direction, at_ms=round(at), bits_per_second=rate,
                          scheduled_ms=due, applied_ms=now()))
        snapshots.append(snapshot())
        if sent(before, snapshots[-1], direction) <= 0:
            raise ValueError(f"no {direction} traffic before the step at {at / 1000:g}s")
        return True

    def sample_wire(origin):
        nonlocal sample_ms
        if sample_ms <= end_ms and now() >= origin + sample_ms:
            sample = reading(start=not readings, cross=traffic is not None)
            row = wire_sample(sample, origin)
            if traffic is not None:
                if traffic.sender is None:
                    start, stop = cross_traffic.cross_traffic_schedule(profile[cross_direction], origin + begin)
                    traffic.start_sender(start, stop)
                traffic.sample(sample, at_ms=origin + row["time_ms"])
            print(json.dumps(row), file=wire)
            if len(readings) < 2 and row["time_ms"] >= (begin, end_ms)[len(readings)]:
                readings.append(sample)
            sample_ms = (int(row["time_ms"] // WIRE_MS) + 1) * WIRE_MS

    row = ROWS[adapter]
    observer = supervisor.observer(row.transport, browser="chromium" in row.impaired_components,
                                   report=row.transport == "quic" and mode == "sender",
                                   proxy=adapter == "webrtc-livekit-sfu",
                                   cross_traffic=traffic is not None,
                                   cross_traffic_flows=traffic.flows if traffic is not None else None)
    with (observer.observe(), supervisor.peer(command("peer"), env=environments["peer"]) as peer,
          (runner_dir / "wire_series.jsonl").open("w") as wire):
        origin, completed, impaired_pid = supervisor.run(
            peer, command("impaired"), env=environments["impaired"] | observer.environment,
            read_anchor=lambda started: read_origin(control, started),
            phases=len(events), scheduled=lambda i, start: start + begin + events[i][0],
            apply=apply, sample=sample_wire)
    if origin is None:
        raise ValueError("missing origin.json")
    missing = len(events) - completed + 2 - len(readings)
    if missing:
        raise ValueError(f"adapter exited before {missing} steps or readings")
    if traffic is not None:
        traffic.stop()
    snapshots.append(snapshot())
    for direction in {step["direction"] for step in steps}:
        if sent(*snapshots[-2:], direction) <= 0:
            raise ValueError(f"no traffic after the last impairment step on {direction}")
    def media_crossed(direction):
        if traffic is None:
            return sent(snapshots[0], snapshots[-1], direction)
        opposite = "down" if direction == "up" else "up"
        counter = lambda reading: netns.media_counter(reading[opposite]["ingress_filters"])["bytes"]
        return counter(snapshots[-1]) - counter(snapshots[0])

    totals = {direction: dict(bytes=media_crossed(direction)) for direction in LINKS}
    report = dict(backend="linux-netem", profile=profile["name"], seed=profile["seed"], warmup_s=warmup_s,
                  pids=dict(impaired=impaired_pid, peer=peer.pid), flows=observer.evidence(),
                  origin_ms=origin, **totals, steps=steps, snapshots=snapshots, scored=readings)
    if traffic is not None:
        counts = cross_traffic.cross_traffic_counters(snapshots[-1], cross_direction)
        report["cross_traffic"] = traffic.evidence(
            counts["cross_traffic_offered"]["bytes"], counts["cross_traffic_delivered"]["bytes"])
    (runner_dir / "impairment.json").write_text(json.dumps(report))

if __name__ == "__main__":
    with sys.stdin:
        config = json.load(sys.stdin)
    for key in ("source", "work", "control", "runner_dir"):
        config[key] = Path(config[key])
    supervise(**config)
