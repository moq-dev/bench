"""SYNTHETIC data. Every number here is drawn from a hash and says nothing about any transport.

It has the exact shape of a real run, so tests can prove what the publisher accepts, and the site
can be built, tested or previewed in public without a benchmark result.
"""

import hashlib
import json
import random
import subprocess
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from functools import cache
from pathlib import Path

from grader.perceptual import DNSMOS_MODEL
from grader.report import EPOCH, SCHEMA_VERSION
from grader.video import freeze
from runner.bundle import fingerprint, index
from runner import netns, flows, cross_traffic, presentation
from runner.matrix import MOQ_REV, POLICY, ROWS, SEEDS, Cell, matrix
from runner.netns import IMPAIRED_IP, PEER_IP
from runner.transport import WIRE_MS, merge, transitions, verify, wire_sample
from . import run

NOTE = "SYNTHETIC: made up, not a measurement"
RUNS = (("2020-01-01T0000Z-0000000", "0" * 40), ("2020-02-01T0000Z-1111111", "1" * 40), ("2020-03-01T0000Z-2222222", "2" * 40))
SIZES = ((320, 180), (640, 360), (1280, 720))


def draw(cell: Cell, seed: int, salt: str) -> random.Random:
    """Seed a generator from the cell's name, so no row is better by design."""
    return random.Random(hashlib.sha256(f"{salt}/{cell.path}".encode()).digest() + bytes([seed]))


def sound(bad, dead):
    """Include signed peaks and missing estimates in the synthetic tables."""
    return dict(clicks=round(18 * bad), buzz_ms=170.67 * round(4 * bad),
                clipped_samples=0 if dead else round(7 * bad), true_peak_dbtp=None if dead else -5 + 6 * bad,
                loudness_lufs=None if dead else -23 - 5 * bad, dnsmos_sig=None if dead else 3.8 - bad,
                dnsmos_bak=None if dead else 4.1 - bad, dnsmos_ovr=None if dead else 3.5 - 2 * bad)


def report(cell: Cell, seed: int, salt: str) -> dict:
    """Make up scores. Clean passes its gates, and some impaired seeds measure nothing."""
    base, wobble = draw(cell, 0, salt), draw(cell, seed, salt)
    bad = 0 if cell.scenario == "clean" else base.random() ** 2
    dead, late = bad > 0.9, bad > 0.6 and seed != 2
    jig = 0.9 + 0.2 * wobble.random()

    def spread(low, high):
        return dict(p50=low * jig, p95=high * jig, p99=1.2 * high * jig)

    delay = 60 + 1500 * bad
    recovery = {}
    if cell.dynamic:
        recovery["recovery"] = dict(time_to_720p_ms=None if dead or late else 5000 * bad * jig,
                                    time_to_latency_ms=None if dead else 2000 * bad * jig)
    received = 0.0 if dead else 100 - 60 * bad * jig
    return dict(
        schema_version=SCHEMA_VERSION, epoch=EPOCH, dnsmos_model_sha256=DNSMOS_MODEL[1],
        startup=dict(warmup_s=POLICY["warmup_s"], time_to_first_frame_ms=None if dead else 200 * jig + 900 * bad,
                     time_to_720p_ms=None if dead or late else 9000 * jig + 14000 * bad,
                     time_to_first_audio_ms=None if dead else 150 * jig + 500 * bad),
        video=dict(**recovery, frames_received_pct=received, freeze_pct=100.0 if dead else 45 * bad * jig,
                   max_freeze_ms=10000.0 if dead else 150 + 3000 * bad * jig if bad else 0,
                   cadence_jitter_ms=None if dead else 35 * bad * jig, unreadable_frames=0 if dead else int(5 * bad * jig),
                   effective_fps=0.3 * received,
                   latency_ms=None if dead else spread(delay, 1.6 * delay),
                   vmaf=None if dead else dict(mean=95 - 40 * bad * jig, p05=85 - 55 * bad * jig)),
        audio=dict(sound(bad, dead), audio_coverage_pct=0.0 if dead else 100 - 25 * bad * jig, silence_pct=100.0 if dead else 20 * bad * jig,
                   underruns=int(12 * bad), latency_ms=None if dead else spread(delay - 5, 1.3 * delay),
                   visqol_mos=None if dead else 4.4 - 1.8 * bad * jig),
        av_sync=dict(lip_sync_ms=None if dead else dict(p05=-20 - 100 * bad, p50=(wobble.random() - 0.5) * (20 + 80 * bad),
                                                      p95=25 + 90 * bad, p99=40 + 100 * bad, abs_p95=30 + 110 * bad),
                     within_10ms_pct=None if dead else 90 - 60 * bad, within_45ms_pct=None if dead else 100 - 50 * bad))


def manifest(cell: Cell, marked: bool, sizes) -> dict:
    """Fill in the runtime observations the runner demands of this row."""
    row = ROWS[cell.adapter]
    hop = dict(local=f"{IMPAIRED_IP}:40000", remote=f"{PEER_IP}:50000")

    def role(components, transport):
        return dict(adapter=cell.adapter, mode=cell.mode, transport=transport, topology=row.topology,
                    video_codec="h264", audio_codec="opus",
                    versions={name: MOQ_REV if name.startswith("moq") else "0.0.0" for name in components})

    impaired = role(row.impaired_components, row.transport)
    peer = role(row.peer_components, row.peer_transport or row.transport)
    impaired["ice_pair" if row.transport == "webrtc-udp" else "hop"] = hop
    if row.topology == "p2p":
        peer["ice_pair"] = dict(local=hop["remote"], remote=hop["local"])
    if row.topology in ("relay", "sfu", "playback-relay"):
        peer["server_pid"] = 4
    sender, receiver = (impaired, peer) if cell.mode == "sender" else (peer, impaired)
    sender.update(encoder="synthetic encoder", audio_bitrate_bps=32000, opus_mode=None)
    receiver.update(decoder="synthetic decoder", decoded_sizes=sizes)
    (sender if row.transport == "webrtc-udp" else receiver)["h264_profile"] = "42c01f"
    owner = impaired if cell.mode == "sender" or row.receiver_bytes_role == "impaired" else peer
    owner["encoded_bytes"] = {cell.direction: 1_000_000}
    if row.transport == "webrtc-udp":
        cpu = 0 if cell.scenario == "clean" else 0.125
        limits = dict(quality_limitation_reason="none", quality_limitation_durations=dict(bandwidth=0, cpu=cpu, none=10 - cpu, other=0))
        sender["cpu_limited_pct"] = 10 * cpu
        if row.topology == "p2p":
            sender.update(limits)
    if row.topology == "sfu":
        rids = ["q", "h", "f"]
        sender["simulcast"] = dict(
            encodings=[dict(rid=rid, active=True, scale_resolution_down_by=4 >> i) for i, rid in enumerate(rids)],
            sdp_rids=rids, sdp_video_codecs=["h264"],
            layers=[dict(rid=rid, active=True, codec="video/h264", encoder="synthetic encoder", frames_sent=300 * (i + 1),
                         bytes_sent=90000 << i, frame_width=width, frame_height=height, **limits)
                    for i, (rid, (width, height)) in enumerate(zip(rids, SIZES))])
        peer.setdefault("simulcast", {})["sfu_rids"] = rids
    if row.topology in ("relay", "playback-relay"):
        receiver["ladder"] = dict(
            catalog_renditions=[dict(name=f"{height}p", codec="avc1.42c01f", width=width, height=height) for width, height in SIZES])
        sender["ladder"] = dict(
            active_renditions=[dict(name=f"{height}p", frames_sent=300, bytes_sent=90000 << i) for i, (_, height) in enumerate(SIZES)])
        if row.transport == "websocket-tcp":
            peer["relay_sessions"] = [dict(transport="websocket", remote=hop["local"])]
        if cell.scenario == "clean" and cell.mode == "sender":
            seconds = POLICY["warmup_s"] + POLICY["duration_s"]["clean"]
            sender["publisher_reports"] = [
                dict(renditions={r["name"]: dict(frames=r["frames_sent"] * second // seconds)
                                 for r in sender["ladder"]["active_renditions"]})
                for second in range(1, seconds + 1)]
    min_req, max_req = cell.latency_budget
    if min_req is not None or max_req is not None:
        floor, cap = row.applied_budget(min_req, max_req)
        receiver["latency_budget"] = dict(requested_min_ms=min_req, requested_max_ms=max_req,
                                          applied_min_ms=floor, applied_max_ms=cap)
    value = merge(cell, impaired, peer)
    return value | ({"synthetic": NOTE} if marked else {})


def impairment(cell: Cell, seed: int, observed: dict, wire: Path) -> dict:
    """Fill in the kernel counters and steps, then take the runner's own verdict on them."""
    profile = cell.profile_data(seed)
    scheduled = 5000 + 1000 * POLICY["warmup_s"]
    capacity = profile.get(cell.direction, {}).get("rate", {}).get("bits_per_second", 4_000_000)
    per_ms = (0.5 + 0.5 * draw(cell, seed, "link").random()) * min(capacity, 4_000_000) / 8000
    cross = netns.cross_traffic_spec(profile.get(cell.direction, {}))
    queue_bytes = cross_traffic.cross_traffic_queue_bytes(profile[cell.direction]) if cross is not None else 0

    def reading(ms):
        def side(direction):
            offered = int(per_ms * ms / (1 - profile.get(direction, {}).get("loss", 0)))
            stats = dict(bytes=offered, packets=offered // 1200)
            drops = ms // 3000 if cell.scenario != "clean" else 0
            filters = [dict(pref=20, options=dict(actions=[dict(stats=stats)]))]
            result = dict(qdiscs=[dict(bytes=int(per_ms * ms), backlog=0, drops=drops),
                                  dict(options=dict(seed=netns.netem_seed(profile, direction)), drops=drops)],
                          filters=filters)
            if cross is not None:
                tcp = dict(bytes=max(1, offered // 2), packets=max(1, offered // 2400))
                result["egress_filters"] = [
                    dict(pref=pref, options=dict(actions=[dict(stats=tcp if pref in (10, 11) else stats)]))
                    for pref in (10, 11, 20)]
                result["ingress_filters"] = [
                    dict(pref=pref, options=dict(actions=[dict(stats=tcp if pref in (10, 11) else stats)]))
                    for pref in (10, 11, 20)]
            return result

        return dict(time_ms=5000 + ms, up=side("up"), down=side("down"))

    warmup, whole = 1000 * POLICY["warmup_s"], 1000 * (POLICY["warmup_s"] + POLICY["duration_s"][cell.scenario])
    crossed = dict(bytes=int(per_ms * whole))
    value = dict(backend="linux-netem", profile=profile["name"], seed=seed, warmup_s=POLICY["warmup_s"], origin_ms=5000,
                 pids=dict(impaired=2, peer=3),
                 flows=[dict(observed.get("ice_pair") or observed["hop"], interface="veth-a",
                             protocol=flows.protocol(observed["transport"]), up=crossed["bytes"], down=crossed["bytes"],
                             **({"established": True} if flows.protocol(observed["transport"]) == "tcp" else {}))],
                 up=crossed, down=crossed, snapshots=[reading(whole)], scored=[reading(warmup), reading(whole)],
                 steps=[dict(direction=way, at_ms=round(at), bits_per_second=rate, scheduled_ms=scheduled + at,
                             applied_ms=scheduled + at + 1) for at, way, rate in transitions(profile)])
    if cross is not None:
        start, stop = cross_traffic.cross_traffic_schedule(profile[cell.direction], 5000 + warmup)
        value["cross_traffic"] = dict(
            direction=cell.direction, protocol="tcp", cc="cubic", port=netns.CROSS_TRAFFIC_PORT,
            flows=cross["flows"], queue_bytes=queue_bytes,
            scheduled_start_ms=start, actual_start_ms=start + 1,
            scheduled_stop_ms=stop, actual_stop_ms=stop + 1,
            offered_bytes=100_000, delivered_bytes=90_000,
            peak_backlog_bytes=queue_bytes,
        )
    with wire.open("w") as file:
        for ms in range(0, whole + 1, WIRE_MS):
            print(json.dumps(wire_sample(reading(ms), 5000)), file=file)
    return value | dict(verdict=verify(cell, seed, observed, value, dict(origin_ms=5000), wire))


@cache
def timeline(seconds, clean, dead, unreadable, native_seed):
    """Make one consistent set of frames, layer counts and native hand-off times."""
    warmup = POLICY["warmup_s"]
    wobble, rows, shown, changed = random.Random(NOTE), [], -1, None
    stall = 1000 * (warmup + seconds / 2)
    raw = dict(origin_ms=5000, video=[], audio=[])
    for i in range(0 if dead else 30 * (warmup + seconds)):
        at = i * 1000 / 30
        delay = 60 + 400 * max(0, 1 - abs(at - stall) / 4000) + wobble.uniform(0, 12)
        small = at < 4000 or not clean and stall <= at < stall + 5000
        width, height = SIZES[1] if small else SIZES[2]
        raw["video"].append(dict(capture_ms=raw["origin_ms"] + at + delay, width=width, height=height))
    played = presentation.project(raw, native_seed)[0] if native_seed else raw
    sizes, steady = Counter(), Counter()
    for i, frame in enumerate(played["video"]):
        at = frame["capture_ms"] - raw["origin_ms"]
        fresh = (clean or not stall <= i * 1000 / 30 < stall + 700)
        shown = i if fresh else shown
        lost = 30 * warmup <= i < 30 * warmup + unreadable
        delay = at - shown * 1000 / 30
        if fresh and not lost:
            changed = at
        size = f"{frame['width']}x{frame['height']}"
        sizes[size] += 1
        if shown >= 30 * warmup:
            steady[size] += 1
        rows.append(json.dumps(dict(
            capture_index=i, phase="steady" if shown >= 30 * warmup else "warmup", frame_id=None if lost else shown,
            capture_ms=at, latency_ms=None if lost else delay, fresh=fresh and not lost,
            lip_sync_ms=None if lost else round(wobble.uniform(-12, 12) + delay / 20, 3),
            freeze_ms=freeze(changed, at, 0), width=frame["width"], height=frame["height"])))
    return "".join(line + "\n" for line in rows).encode(), raw, sizes, steady


def device(cell, seed, observed, raw):
    evidence = dict(plane="user", source=cell.presentation, device=presentation.DEVICE)
    if cell.presentation == "runner":
        return dict(evidence, raw_timestamps=raw, applied=presentation.applied_delays(seed))
    count = len(raw["video"])
    refresh = presentation.REFRESH_MS
    delays = dict(audio_output_ms=presentation.DEVICE["audio_output_ms"], decoded_frames=count,
                  refresh_ms=refresh, playing_refresh_ms=refresh, scanout_ms=refresh if count else 0,
                  display_feedback_ms=0 if count else None)
    if ROWS[cell.adapter].canvas:
        delays.update(speaker_withdrawn_ms=0, display_feedback_ms=None)
    observed["receiver"] = dict(presentation=delays)
    return dict(evidence, observed=delays)


@cache
def clip(seconds: int) -> bytes:
    """Render a placeholder that says what it is and what time it is."""
    text = "drawtext=text='SYNTHETIC DATA %{pts} s':fontcolor=white:fontsize=48:x=(w-tw)/2:y=(h-th)/2"
    return subprocess.check_output([
        "ffmpeg", "-v", "error", "-f", "lavfi", "-i", f"color=c=0x333333:s=1280x360:r=5:d={seconds}", "-vf", text, "-c:v", "libx264",
        "-threads", "1", "-g", "5", "-pix_fmt", "yuv420p", "-movflags", "frag_keyframe+empty_moov", "-f", "mp4", "pipe:1"])


def host_log(cell, seed, topology, start, seconds):
    """Exercise the real PID join and aggregation with made-up process trees."""
    rng = draw(cell, seed, "resources")
    roles = [2, 3, 4] if topology in ("relay", "sfu", "playback-relay") else [2, 3]
    cores = {pid: rng.random() for pid in roles}
    rows = []
    for at in (0, seconds):
        processes = [dict(pid=100 + pid, ns_pid=pid, ppid=103 if pid == 4 else 101,
                          cpu_s=cores[pid] * at, rss_bytes=rng.randrange(10_000_000, 500_000_000)) for pid in roles]
        rows.append(json.dumps(dict(note=NOTE, time_ns=round((start + at) * 10**9), processes=processes,
                                    cpu_s=sum(cores.values()) * at, idle_s=(len(roles) + 1 - sum(cores.values())) * at,
                                    steal_s=0, used_bytes=sum(p["rss_bytes"] for p in processes), max_wait=dict(wait_ms=0))))
    return "\n".join(rows) + "\n"


def prewarm_clips() -> dict[int, bytes]:
    """Encode each synthetic clip duration once before fanning out across run workers."""
    durations = {POLICY["warmup_s"] + POLICY["duration_s"][cell.scenario] for cell in matrix()}
    with ThreadPoolExecutor() as pool:
        return dict(zip(durations, pool.map(clip, durations)))


def bundle(root: Path, salt: str = "", marked: bool = True, clips: dict[int, bytes] | None = None):
    """Write a full matrix that passes every check, except that marked data can never be published."""
    completed = {}
    if clips is None:
        clips = prewarm_clips()
    for cell in matrix():
        warmup, seconds = POLICY["warmup_s"], POLICY["duration_s"][cell.scenario]
        for seed in SEEDS:
            path = root / cell.path / str(seed)
            path.mkdir(parents=True)
            scores = report(cell, seed, salt)
            video = scores["video"]
            key = (seconds, cell.scenario == "clean", video["vmaf"] is None, video["unreadable_frames"],
                   seed if cell.presentation == "runner" else None)
            rows, raw, sizes, steady = timeline(*key)
            observed = manifest(cell, marked, sizes)
            video["resolution_histogram"] = steady
            shown = device(cell, seed, observed, raw)
            for name, value in (("adapter.json", observed), ("impairment.report.json", impairment(cell, seed, observed, path / "wire_series.jsonl")),
                                ("presentation.json", shown), ("report.json", scores)):
                (path / name).write_text(json.dumps(value))
            (path / "profile.toml").write_text(cell.profile(seed))
            (path / "host.jsonl").write_text(host_log(cell, seed, observed["topology"], 5 + warmup, seconds))
            (path / "timeline.jsonl").write_bytes(rows)
            (path / "comparison.mp4").write_bytes(clips[warmup + seconds])
            completed[cell, seed] = fingerprint(path)
    (root / "index.json").write_text(json.dumps(index(root, completed)))


def made(output: Path, run_id: str, commit: str, clips: dict[int, bytes] | None = None) -> tuple:
    """Make one marked run, and say where each cell's evidence is. The newest run shows every kind of gap."""
    cells = list(matrix())
    failed_cell = next(
        cell
        for cell in cells
        if cell.adapter == "webrtc-mediasoup-sfu" and cell.mode == "receiver" and cell.scenario == "bw-drop"
    )
    root = output / "bundles" / run_id
    bundle(root, salt=run_id, clips=clips)
    captures = {cell: {seed: run.capture(root, cell, seed)[1] for seed in SEEDS} for cell in cells}
    gaps = {}
    if run_id == RUNS[-1][0]:
        for cell, status, reason in ((cells[12], "missing", "Not in this run"),
                                     (cells[31], "void", "SYNTHETIC: contended host"),
                                     (failed_cell, "failed", "SYNTHETIC: adapter exited early")):
            gaps[cell] = dict(status=status, reason=reason)
            del captures[cell]
    return (run.describe(captures, gaps, run_id, commit, "synthetic", run.machine()),
            {cell: root / cell.path for cell in captures})
