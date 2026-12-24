"""SYNTHETIC data. Every number here is drawn from a hash and says nothing about any transport.

It has the exact shape of a real run, so tests can prove what the publisher accepts, and the site
can be built, tested or previewed in public without a benchmark result.
"""

import hashlib
import json
import random
import subprocess
from functools import cache
from pathlib import Path

from grader.report import EPOCH, SCHEMA_VERSION
from runner.bundle import fingerprint, index
from runner.matrix import MOQ_REV, POLICY, ROWS, SEEDS, Cell, matrix
from runner.netns import IMPAIRED_IP, PEER_IP
from runner.transport import transitions, verify
from . import run

NOTE = "SYNTHETIC: made up, not a measurement"
RUNS = (("2020-01-01T0000Z-0000000", "0" * 40), ("2020-02-01T0000Z-1111111", "1" * 40), ("2020-03-01T0000Z-2222222", "2" * 40))
SIZES = ((320, 180), (640, 360), (1280, 720))


def draw(cell: Cell, seed: int, salt: str) -> random.Random:
    """Seed a generator from the cell's name, so no row is better by design."""
    return random.Random(hashlib.sha256(f"{salt}/{cell.path}".encode()).digest() + bytes([seed]))


def report(cell: Cell, seed: int, salt: str) -> dict:
    """Make up scores. Clean passes its gates, and some impaired seeds measure nothing."""
    base, wobble = draw(cell, 0, salt), draw(cell, seed, salt)
    bad = 0 if cell.scenario == "clean" else base.random() ** 2
    dead, late = bad > 0.9, bad > 0.6 and seed != 2
    jig = 0.9 + 0.2 * wobble.random()

    def spread(low, high):
        return dict(p50=low * jig, p95=high * jig)

    delay = 60 + 1500 * bad
    received = 0.0 if dead else 100 - 60 * bad * jig
    return dict(
        schema_version=SCHEMA_VERSION, epoch=EPOCH,
        startup=dict(warmup_s=POLICY["warmup_s"], time_to_first_frame_ms=None if dead else 200 * jig + 900 * bad,
                     time_to_720p_ms=None if dead or late else 9000 * jig + 14000 * bad,
                     time_to_first_audio_ms=None if dead else 150 * jig + 500 * bad),
        video=dict(frames_received_pct=received, freeze_pct=100.0 if dead else 45 * bad * jig,
                   max_freeze_ms=10000.0 if dead else 30 + 3000 * bad * jig, effective_fps=0.3 * received,
                   latency_ms=None if dead else spread(delay, 1.6 * delay),
                   vmaf=None if dead else dict(mean=95 - 40 * bad * jig, p05=85 - 55 * bad * jig),
                   resolution_histogram={"1280x720": 300} if not bad else {} if dead else {"1280x720": 90, "640x360": 210}),
        audio=dict(audio_coverage_pct=0.0 if dead else 100 - 25 * bad * jig, silence_pct=100.0 if dead else 20 * bad * jig,
                   underruns=int(12 * bad), latency_ms=None if dead else spread(delay - 5, 1.3 * delay),
                   visqol_mos=None if dead else 4.4 - 1.8 * bad * jig),
        av_sync=dict(lip_sync_ms=None if dead else dict(p50=(wobble.random() - 0.5) * (20 + 80 * bad), p95=25 + 90 * bad),
                     within_10ms_pct=None if dead else 90 - 60 * bad, within_45ms_pct=None if dead else 100 - 50 * bad))


def manifest(cell: Cell, marked: bool) -> dict:
    """Fill in the runtime observations the runner demands of this row."""
    row = ROWS[cell.adapter]
    hop = dict(local=f"{IMPAIRED_IP}:40000", remote=f"{PEER_IP}:50000")
    value = {"adapter": cell.adapter, "mode": cell.mode, "transport": row.transport, "topology": row.topology,
             "video_codec": "h264", "audio_codec": "opus", "encoder": "synthetic encoder", "decoder": "synthetic decoder",
             "versions": {name: MOQ_REV if name.startswith("moq") else "0.0.0" for name in row.components},
             "encoded_bytes": {cell.direction: 1_000_000}, "ice_pair" if row.transport == "webrtc-udp" else "hop": hop}
    if row.topology == "sfu":
        rids = ["q", "h", "f"]
        limits = dict(quality_limitation_reason="none", quality_limitation_durations=dict(bandwidth=0, cpu=0, none=9, other=0))
        value["simulcast"] = dict(
            encodings=[dict(rid=rid, active=True, scale_resolution_down_by=4 >> i) for i, rid in enumerate(rids)],
            sdp_rids=rids, sdp_video_codecs=["h264"], sfu_rids=rids,
            layers=[dict(rid=rid, active=True, codec="video/h264", encoder="synthetic encoder", frames_sent=300 * (i + 1),
                         bytes_sent=90000 << i, frame_width=width, frame_height=height, **limits)
                    for i, (rid, (width, height)) in enumerate(zip(rids, SIZES))])
    if row.topology == "relay":
        value["ladder"] = dict(
            catalog_renditions=[dict(name=f"{height}p", codec="avc1.42c01f", width=width, height=height) for width, height in SIZES],
            active_renditions=[dict(name=f"{height}p", frames_sent=300, bytes_sent=90000 << i) for i, (_, height) in enumerate(SIZES)])
    return value | ({"synthetic": NOTE} if marked else {})


def impairment(cell: Cell, seed: int, observed: dict) -> dict:
    """Fill in the kernel counters and steps, then take the runner's own verdict on them."""
    profile = run.tomllib.loads(cell.profile(seed))
    queues = dict(qdiscs=[{}, dict(options=dict(seed=seed))])
    scheduled = 5000 + 1000 * POLICY["warmup_s"]
    value = dict(backend="linux-netem", profile=profile["name"], seed=seed, warmup_s=POLICY["warmup_s"], origin_ms=5000,
                 up=dict(bytes=1_200_000), down=dict(bytes=1_200_000), snapshots=[dict(up=queues, down=queues)],
                 steps=[dict(direction=way, at_ms=round(at), bits_per_second=rate, scheduled_ms=scheduled + at,
                             applied_ms=scheduled + at + 1) for at, way, rate in transitions(profile)])
    return value | dict(verdict=verify(cell, seed, observed, value, dict(origin_ms=5000)))


def timeline(cell: Cell, seed: int, salt: str) -> str:
    """Make up five frames a second whose delay wanders, with one layer switch."""
    wobble, warmup = draw(cell, seed, salt), POLICY["warmup_s"]
    delay, rows = 60.0, []
    for index_ in range(5 * (warmup + POLICY["duration_s"][cell.scenario])):
        at = index_ * 200
        delay = max(40.0, delay + wobble.uniform(-30, 31))
        width, height = SIZES[2] if at > 9000 else SIZES[1]
        rows.append(json.dumps(dict(
            capture_index=index_, phase="steady" if at >= 1000 * warmup else "warmup", frame_id=index_ * 6, capture_ms=at + delay,
            latency_ms=delay, lip_sync_ms=wobble.uniform(-30, 30), fresh=True, freeze_ms=0, width=width, height=height)))
    return "\n".join(rows) + "\n"


@cache
def clip() -> bytes:
    """Render a one second placeholder that says what it is."""
    text = "drawtext=text='SYNTHETIC DATA':fontcolor=white:fontsize=64:x=(w-tw)/2:y=(h-th)/2"
    return subprocess.check_output([
        "ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=c=0x333333:s=1280x360:r=5:d=1", "-vf", text, "-c:v", "libx264",
        "-pix_fmt", "yuv420p", "-movflags", "frag_keyframe+empty_moov", "-f", "mp4", "pipe:1"])


def bundle(root: Path, salt: str = "", marked: bool = True):
    """Write a full matrix that passes every check, except that marked data can never be published."""
    completed = {}
    for cell in matrix():
        observed = manifest(cell, marked)
        for seed in SEEDS:
            path = root / cell.path / str(seed)
            path.mkdir(parents=True)
            presentation = dict(plane="user", source=cell.presentation, device=POLICY["presentation"])
            for name, value in (("adapter.json", observed), ("impairment.report.json", impairment(cell, seed, observed)),
                                ("presentation.json", presentation), ("report.json", report(cell, seed, salt))):
                (path / name).write_text(json.dumps(value))
            (path / "profile.toml").write_text(cell.profile(seed))
            (path / "host.jsonl").write_text(json.dumps(dict(note=NOTE)) + "\n")
            (path / "timeline.jsonl").write_text(timeline(cell, seed, salt))
            (path / "comparison.mp4").write_bytes(clip())
            completed[cell, seed] = fingerprint(path)
    (root / "index.json").write_text(json.dumps(index(root, completed)))


def site(output: Path, lay_out):
    """Lay out several marked runs. The newest shows every kind of gap."""
    cells = list(matrix())
    for run_id, commit in RUNS:
        root = output / "bundles" / run_id
        bundle(root, salt=run_id)
        captures = {cell: {seed: run.capture(root, cell, seed)[1] for seed in SEEDS} for cell in cells}
        gaps = {}
        if run_id == RUNS[-1][0]:
            for cell, status, reason in ((cells[12], "missing", "Not in this run"),
                                         (cells[31], "void", "SYNTHETIC: contended host"),
                                         (cells[-3], "failed", "SYNTHETIC: adapter exited early")):
                gaps[cell] = dict(status=status, reason=reason)
                del captures[cell]
        lay_out(output, run.describe(captures, gaps, run_id, commit, "synthetic"),
                {cell: root / cell.path for cell in captures})
