"""Negative contracts plus live UDP probes against the pinned shaper."""

import json
import socket
import subprocess
import tempfile
import tomllib
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from . import bundle, host, transport
from grader.report import EPOCH, SCHEMA_VERSION
from .matrix import Cell, GROUPS, POLICY, ROWS, SEEDS, matrix

SENDER = Cell("webrtc-chrome-p2p", "livetok-parity", "low-bw", "sender")
RECEIVER = Cell("webrtc-chrome-p2p", "livetok-parity", "low-bw", "receiver")
LISTEN = "127.0.0.2:4444"


def report():
    return dict(
        epoch=EPOCH, schema_version=SCHEMA_VERSION,
        startup=dict(warmup_s=POLICY["warmup_s"], time_to_first_frame_ms=50, time_to_720p_ms=24253,
                     time_to_first_audio_ms=60),
        video=dict(resolution_histogram={"1280x720": 300}, frames_received_pct=98, freeze_pct=2,
                   max_freeze_ms=100, effective_fps=29, vmaf=dict(mean=99, p05=95),
                   latency_ms=dict(p50=50, p95=70)),
        audio=dict(audio_coverage_pct=100, silence_pct=0, underruns=0, visqol_mos=4.7,
                   latency_ms=dict(p50=60, p95=80)),
        av_sync=dict(lip_sync_ms=dict(p50=-30, p95=10), within_10ms_pct=50, within_45ms_pct=100),
    )


class Runner(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.manifest = dict(adapter=SENDER.adapter, mode="sender", transport="webrtc-udp", topology="p2p",
                             video_codec="h264", audio_codec="opus", encoder="hardware", decoder="libavcodec",
                             versions={"chromium": "145.0.0.1"}, encoded_bytes={"up": 201},
                             ice_pair=dict(local="127.0.0.1:4567", remote=LISTEN))
        self.shaped = dict(profile="low-bw", seed=1, up=dict(bytes=101), down=dict(bytes=9999))

    def verify(self, cell=SENDER):
        (self.root / "profile.toml").write_text(cell.profile(1))
        (self.root / "adapter.json").write_text(json.dumps(self.manifest))
        (self.root / "shaper.report.json").write_text(json.dumps(self.shaped))
        transport.verify(cell, 1, LISTEN, self.root)

    def test_directional_byte_floor(self):
        for cell, other in ((SENDER, "down"), (RECEIVER, "up")):
            self.manifest.update(mode=cell.mode, encoded_bytes={cell.direction: 201})
            self.shaped[other]["bytes"] = 9999
            self.shaped[cell.direction]["bytes"] = 101
            self.verify(cell)
            self.shaped[cell.direction]["bytes"] = 100
            with self.assertRaisesRegex(ValueError, "bypassed"):
                self.verify(cell)

    def test_bad_runtime_observations(self):
        self.verify()
        for key, value in (
            ("video_codec", "vp8"), ("audio_codec", "aac"), ("transport", "websocket"),
            ("encoder", ""), ("versions", {"chromium": "latest"}), ("encoded_bytes", {"up": True}),
            ("ice_pair", dict(local="127.0.0.1:4567", remote="127.0.0.1:4444")),
        ):
            with self.subTest(key=key), patch.dict(self.manifest, {key: value}), self.assertRaises(ValueError):
                self.verify()
        del self.manifest["decoder"]
        with self.assertRaisesRegex(ValueError, "decoder"):
            self.verify()

    def test_native_resolution(self):
        shown = [dict(capture_ms=i, width=640, height=360) for i in range(2)]
        shown += [dict(capture_ms=i, width=1280, height=720) for i in range(2, 300)]
        bundle.native_resolution(dict(video=shown), {"1280x720": 298, "640x360": 2})
        bundle.native_resolution(dict(video=[]), {})
        # The third entry has the right total but moves a frame to another layer.
        for sizes in ({}, None, {"640x360": 1, "1280x720": 299}, {"640x360": 2, "1280x720": 297},
                      {"640x360": -1, "1280x720": 301}, {"bad": 300}):
            with self.subTest(sizes=sizes), self.assertRaisesRegex(ValueError, "decoded_sizes"):
                bundle.native_resolution(dict(video=shown), sizes)

    def test_bad_baseline(self):
        good = report()
        bundle.clean(good, bundle.metrics(good))
        for section, key, value in (
            ("startup", "time_to_first_frame_ms", None), ("startup", "time_to_first_audio_ms", None),
            ("startup", "time_to_720p_ms", None), ("startup", "time_to_720p_ms", 30000.1),
            ("startup", "warmup_s", 0), ("video", "resolution_histogram", {}),
            ("video", "resolution_histogram", {"640x360": 1, "1280x720": 299}), ("video", "effective_fps", 28.99),
            ("video", "frames_received_pct", 97.99), ("video", "vmaf", None),
            ("video", "vmaf", {"mean": 69.99, "p05": 0}), ("audio", "visqol_mos", 2.79),
            ("audio", "audio_coverage_pct", 97.99), ("audio", "silence_pct", 2.01),
            ("av_sync", "lip_sync_ms", None), ("av_sync", "lip_sync_ms", {"p50": -31, "p95": 0}),
            ("av_sync", "within_45ms_pct", 79.99),
        ):
            with self.subTest(key=key), patch.dict(good[section], {key: value}), self.assertRaises(ValueError):
                bundle.clean(good, bundle.metrics(good))

    def test_lock_and_contention(self):
        with patch.object(host, "LOCK", self.root / "lock"), host.exclusive():
            with self.assertRaises(BlockingIOError), host.exclusive():
                self.fail("two concurrent runs")
        samples = [dict(time_ns=i * 10**9, cpu_s=96*i, idle_s=4*i) for i in range(3)]
        adapter = Mock(returncode=None)
        adapter.wait.side_effect = subprocess.TimeoutExpired("adapter", 1)
        with patch.object(host, "sample", side_effect=samples), self.assertRaisesRegex(ValueError, "contended"):
            host.monitor(adapter, Mock(**{"poll.return_value": None}), self.root / "host.jsonl")
        adapter.wait.side_effect = lambda **kwargs: setattr(adapter, "returncode", 0)
        with patch.object(host, "sample", side_effect=samples[:2]):
            host.monitor(adapter, Mock(**{"poll.return_value": None}), self.root / "spike.jsonl")

    def test_matrix(self):
        cells = list(matrix())
        self.assertEqual(len(set(cells)), 9 * 19 + 1)
        self.assertEqual(len(ROWS), 9)
        self.assertEqual(len(set(SEEDS)), 3)
        self.assertEqual({cell.scenario for cell in cells[:10]}, {"clean"})
        with self.assertRaisesRegex(ValueError, "incomplete"):
            bundle.index(self.root, {(SENDER, 1): report()})
        invalid = {"epoch": EPOCH + 1, "schema_version": SCHEMA_VERSION - 1}
        for field in ("epoch", "schema_version"):
            with self.assertRaisesRegex(ValueError, "incompatible"):
                bundle.metrics({**report(), field: invalid[field]})
        self.assertEqual(bundle.summarize([7, 1, 3]), dict(median=3, iqr=3, min=1, max=7))
        self.assertIsNone(bundle.summarize([None, 1, 3]))

    def test_directions(self):
        for group, names in GROUPS.items():
            for name in names:
                if name == "clean":
                    continue
                up, down = [tomllib.loads(Cell(SENDER.adapter, group, name, mode).profile(2))
                            for mode in ("sender", "receiver")]
                self.assertEqual(up["seed"], 2)
                self.assertIn("rate", up["up"])
                self.assertEqual(up["up"], down["down"])
                self.assertEqual(up["down"], down["up"])
                # Every impairment step lands in the scored window, after a 10 s baseline.
                steps = [int(step["at"].removesuffix("s")) - POLICY["warmup_s"]
                         for step in up["up"].get("steps", [])]
                self.assertEqual(steps[:1], [10] if steps else [])
                self.assertLess(max(steps, default=0), POLICY["duration_s"][name])

    def test_live_shaper(self):
        with socket.socket(type=socket.SOCK_DGRAM) as target, socket.socket(type=socket.SOCK_DGRAM) as client:
            target.bind((transport.PEER, 0))
            target.settimeout(5)
            client.settimeout(5)
            address = f"{transport.PEER}:{target.getsockname()[1]}"
            with transport.shape(RECEIVER, 3, self.root, address) as (_, listen):
                ip, port = listen.split(":")
                client.sendto(b"query", (ip, int(port)))
                data, peer = target.recvfrom(100)
                self.assertEqual(data, b"query")
                target.sendto(b"media payload", peer)
                self.assertEqual(client.recv(100), b"media payload")
            actual = json.loads((self.root / "shaper.report.json").read_text())
            self.assertEqual(actual["down"]["bytes"], 13)
            self.assertEqual(actual["up"]["bytes"], 5)
            self.assertEqual(actual["seed"], 3)
            self.assertEqual(actual["rebinds"], 0)
            # The shaper writes a report even when no datagram sees a later phase.
            cell = Cell(SENDER.adapter, "bufferbloat", "cellular-step", "sender")
            with self.assertRaises(subprocess.CalledProcessError):
                with transport.shape(cell, 1, self.root, address) as (_, listen):
                    ip, port = listen.split(":")
                    client.sendto(b"first phase", (ip, int(port)))
                    target.recv(100)
            failed = json.loads((self.root / "shaper.report.json").read_text())
            self.assertEqual((failed["profile"], failed["seed"]), ("cellular-step", 1))
            self.assertEqual(failed["up"]["bytes"], len(b"first phase"))

    def test_publication_requires_unchanged_complete_evidence(self):
        ready = {}
        for seed in SEEDS:
            path = self.root / SENDER.path / str(seed)
            path.mkdir(parents=True)
            for name in (*bundle.TRANSPORT, "timeline.jsonl", "comparison.mp4"):
                (path / name).write_text("test fixture")
            (path / "report.json").write_text(json.dumps(report()))
            ready[SENDER, seed] = bundle.fingerprint(path)

        with patch.object(bundle, "matrix", return_value=[SENDER]):
            result = bundle.index(self.root, ready)
            summary = result["cells"][str(SENDER.path)]
            self.assertEqual(summary["video.frames_received_pct"]["median"], 98)
            self.assertEqual(summary["audio.silence_pct"]["median"], 0)
            self.assertEqual(summary["startup.time_to_720p_ms"]["median"], 24253)
            (path / "adapter.json").write_text("{}")
            with self.assertRaisesRegex(ValueError, "changed evidence"):
                bundle.index(self.root, ready)
            (path / "comparison.mp4").unlink()
            with self.assertRaisesRegex(ValueError, "missing evidence"):
                bundle.index(self.root, ready)

    def test_webtransport_without_local_port(self):
        cell = Cell("moq-js-direct", SENDER.group, SENDER.scenario, SENDER.mode)
        self.manifest.update(adapter=cell.adapter, topology="direct-browser-server", transport="webtransport",
                             hop={"remote": LISTEN}, versions={"moq": transport.MOQ_REV, "chromium": "1.2.3"})
        del self.manifest["ice_pair"]
        self.verify(cell)
        self.manifest["hop"]["local"] = "192.0.2.1:1234"
        with self.assertRaisesRegex(ValueError, "loopback"):
            self.verify(cell)

    def test_ladder_evidence_is_required(self):
        cell = Cell("webrtc-livekit-sfu", SENDER.group, SENDER.scenario, SENDER.mode)
        self.manifest.update(adapter=cell.adapter, topology="sfu", versions={"chromium": "1.2.3", "livekit": "1.2.3"})
        with self.assertRaisesRegex(ValueError, "missing simulcast"):
            self.verify(cell)

    def test_target_handshake(self):
        source = self.root / "source"
        source.mkdir()
        executable = self.root / "adapters" / SENDER.adapter / "run"
        executable.parent.mkdir(parents=True)
        executable.write_text("""#!/usr/bin/env python3
import json, socket, sys
from pathlib import Path
args = dict(zip(sys.argv[1::2], sys.argv[2::2]))
assert args["--shaper-addr"] == "-"
def address(pair):
    return "%s:%d" % pair
target = socket.socket(type=socket.SOCK_DGRAM)
client = socket.socket(type=socket.SOCK_DGRAM)
target.bind(("127.0.0.1", 0))
target.settimeout(5)
client.settimeout(5)
print(address(target.getsockname()), flush=True)
ip, port = input().split(":")
client.connect((ip, int(port)))
size = client.send(b"probe")
data, peer = target.recvfrom(100)
target.sendto(data, peer)
assert client.recv(100) == data
manifest = """ + repr(self.manifest) + """
manifest.update(ice_pair=dict(local=address(client.getsockname()), remote=address(client.getpeername())),
                encoded_bytes={"up": size})
Path(args["--manifest-out"]).write_text(json.dumps(manifest))
""")
        executable.chmod(0o755)
        with patch.object(transport, "ROOT", self.root):
            pins = transport.capture(SENDER, 1, source, self.root)
        self.assertEqual(pins, self.manifest["versions"])

    def test_invalid_target(self):
        stream = self.root / "target"
        for line in (b"", b"127.0.0.1:0\n", b"127.0.0.2:1234\n", b"127.0.0.1:65536\n"):
            stream.write_bytes(line)
            with stream.open("rb") as file, self.assertRaises(ValueError):
                transport.read_target(file)
        with patch.object(transport.select, "select", return_value=([], [], [])), self.assertRaises(TimeoutError):
            transport.read_target(None)
