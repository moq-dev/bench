"""Negative contracts plus live captures across real network namespaces."""

import json
import math
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import tomllib
import unittest
from collections import Counter
from pathlib import Path
from unittest.mock import Mock, patch

import numpy as np

from grader.audio import write_wav
from . import bundle, host, netns, presentation, transport
from grader.report import EPOCH, SCHEMA_VERSION
from .matrix import Cell, GROUPS, POLICY, ROWS, SEEDS, matrix

SENDER = Cell("webrtc-chrome-p2p", "livetok-parity", "low-bw", "sender")
RECEIVER = Cell("webrtc-chrome-p2p", "livetok-parity", "low-bw", "receiver")
FIXTURES = Path(__file__).resolve().parent / "fixtures"
# What headless Chromium reports for two frames.
BROWSER = dict(refresh_ms=16.6, playing_refresh_ms=16.7, scanout_ms=16.6, display_feedback_ms=-0.2, audio_output_ms=30, decoded_frames=2)
PAIR = dict(local="10.231.0.1:4567", remote="10.231.0.2:4444")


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
                             versions={"chromium": "145.0.0.1"}, encoded_bytes={"up": 201}, ice_pair=PAIR)
        queues = dict(qdiscs=[{}, dict(options=dict(seed=1))])
        self.impaired = dict(backend="linux-netem", profile="low-bw", seed=1, origin_ms=5000, steps=[],
                             snapshots=[dict(up=queues, down=queues)], up=dict(bytes=101), down=dict(bytes=9999))

    def verify(self, cell=SENDER, origin=5000):
        return transport.verify(cell, 1, self.manifest, self.impaired, dict(origin_ms=origin))

    def test_directional_byte_floor(self):
        for cell, other in ((SENDER, "down"), (RECEIVER, "up")):
            self.manifest.update(mode=cell.mode, encoded_bytes={cell.direction: 201})
            self.impaired[other]["bytes"] = 9999
            self.impaired[cell.direction]["bytes"] = 101
            self.verify(cell)
            self.impaired[cell.direction]["bytes"] = 100
            with self.assertRaisesRegex(ValueError, "bypassed"):
                self.verify(cell)

    def test_bad_runtime_observations(self):
        self.verify()
        for key, value in (
            ("video_codec", "vp8"), ("audio_codec", "aac"), ("transport", "websocket"),
            ("encoder", ""), ("versions", {"chromium": "latest"}), ("encoded_bytes", {"up": True}),
            ("ice_pair", {**PAIR, "remote": "127.0.0.1:4444"}), ("ice_pair", {**PAIR, "remote": "10.231.0.1:4444"}),
            ("ice_pair", {**PAIR, "local": "10.231.0.2:4567"}), ("ice_pair", {**PAIR, "remote": "10.231.0.2:0"}),
            ("ice_pair", {**PAIR, "local": "192.0.2.1:4567"}), ("ice_pair", {"remote": PAIR["remote"]}),
        ):
            with self.subTest(key=key), patch.dict(self.manifest, {key: value}), self.assertRaises(ValueError):
                self.verify()
        del self.manifest["decoder"]
        with self.assertRaisesRegex(ValueError, "decoder"):
            self.verify()

    def test_bad_impairment(self):
        self.verify()
        unseeded = dict(qdiscs=[{}, dict(options=dict(seed=2))])
        for key, value in (("backend", "moq-shaper"), ("profile", "3g"), ("seed", 2), ("seed", True),
                           ("up", {}), ("down", dict(bytes=0)), ("steps", [dict(direction="up", at_ms=0, bits_per_second=1)]),
                           ("snapshots", [dict(up=unseeded, down=unseeded)])):
            with self.subTest(key=key), patch.dict(self.impaired, {key: value}), self.assertRaises(ValueError):
                self.verify()
        with self.assertRaisesRegex(ValueError, "disagree on origin_ms"):
            self.verify(origin=5001)

    def test_step_schedule(self):
        cell = Cell(SENDER.adapter, "bufferbloat", "cellular-step", "sender")
        steps = [dict(direction="up", at_ms=at, bits_per_second=rate, scheduled_ms=35000 + at, applied_ms=35001 + at)
                 for at, rate in ((10000, 500_000), (20000, 2_000_000))]
        self.impaired.update(profile="cellular-step", steps=steps)
        self.verify(cell)
        for bad in (steps[:1], steps[::-1], [steps[0], {**steps[1], "bits_per_second": 1}],
                    [steps[0], {**steps[1], "applied_ms": 54999}], [steps[0], {**steps[1], "applied_ms": 56000}]):
            with self.subTest(steps=bad), patch.dict(self.impaired, steps=bad), self.assertRaisesRegex(ValueError, "step"):
                self.verify(cell)

    def test_merge(self):
        near = dict(mode="sender", encoder="x264", versions=dict(chromium="1.2.3"), ice_pair=PAIR)
        far = dict(mode="sender", decoder="lavc", versions=dict(other="1.2.4"),
                   ice_pair=dict(local=PAIR["remote"], remote=PAIR["local"]))
        merged = transport.merge(SENDER, near, far)
        self.assertEqual((merged["ice_pair"], merged["encoder"], merged["decoder"]), (PAIR, "x264", "lavc"))
        self.assertEqual(merged["versions"], dict(chromium="1.2.3", other="1.2.4"))
        self.assertEqual(merged["peer"], far)
        for key, value in (("mode", "receiver"), ("versions", dict(chromium="9.9.9")), ("ice_pair", PAIR), ("ice_pair", None)):
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, "roles"):
                transport.merge(SENDER, near, {**far, key: value})
        # An SFU's own peer uses the clean loopback, so only the impaired hop counts.
        relayed = Cell("webrtc-livekit-sfu", SENDER.group, SENDER.scenario, SENDER.mode)
        lan = dict(local="127.0.0.1:1", remote="127.0.0.1:2")
        self.assertEqual(transport.merge(relayed, near, {**far, "ice_pair": lan})["ice_pair"], PAIR)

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
        samples = [dict(time_ns=i * 10**9, cpu_s=96*i, idle_s=4*i, max_wait=dict(wait_ms=host.MAX_WAIT_MS)) for i in range(3)]
        adapter = Mock(returncode=None, pid=os.getpid())
        adapter.wait.side_effect = subprocess.TimeoutExpired("adapter", 1)
        with self.assertRaisesRegex(host.ContendedHost, "saturation"):
            host.monitor(adapter, self.root / "host.jsonl", 5, Mock(side_effect=samples))
        adapter.wait.side_effect = lambda **kwargs: setattr(adapter, "returncode", 0)
        host.monitor(adapter, self.root / "spike.jsonl", 5, Mock(side_effect=samples[:2]))

    def test_failure_beats_contention(self):
        starved = dict(time_ns=0, cpu_s=0, idle_s=0, max_wait=dict(wait_ms=host.MAX_WAIT_MS + 1))
        for code, error in ((1, subprocess.CalledProcessError), (0, host.ContendedHost), (None, host.ContendedHost)):
            with self.subTest(code=code), self.assertRaises(error):
                host.monitor(Mock(returncode=code, pid=os.getpid()), self.root / f"{code}.jsonl", 5, Mock(return_value=starved))

    def record(self, *outcomes, idle=lambda now: True, recorder=None):
        """Record one capture on a fake clock. Return its folder, attempts, and what each attempt found in its own."""
        source, folder = self.root / "source", self.root / "work"
        source.mkdir(exist_ok=True)
        (source / "video").touch()
        clock, found = [0.0], []
        outcomes = iter(outcomes)

        def capture(work):
            found.append(list(work.iterdir()))
            (work / "media").touch()
            clock[0] += 40
            outcome = next(outcomes)
            if callable(outcome):
                outcome = outcome(source)
            if outcome:
                raise outcome
            return "pins"

        def cpu():
            # One core, which other work holds unless `idle`.
            cpu.idle_s += idle(clock[0])
            return dict(cpu_s=clock[0] - cpu.idle_s, idle_s=cpu.idle_s)

        cpu.idle_s = 0
        with (patch.object(host.time, "monotonic", lambda: clock[0]), patch.object(host, "host_cpu", cpu),
              patch.object(host.time, "sleep", lambda seconds: clock.__setitem__(0, clock[0] + seconds))):
            work, pins, attempts = (recorder or host.Recorder(5)).record(folder, source, capture)
        self.assertEqual((pins, [file.name for file in folder.iterdir()]), ("pins", [work.name]))
        return work, attempts, found

    def test_contention_is_recorded_again(self):
        void = host.ContendedHost("contended host: test", [dict(idle_s=0)])
        self.assertEqual(self.record(None)[1], dict(attempts=1, voids=[]))
        shutil.rmtree(self.root / "work")
        work, attempts, found = self.record(void, void, None)
        # Every attempt starts empty, and the voided ones are gone.
        self.assertEqual((work.name, found), ("3", [[], [], []]))
        self.assertEqual(attempts["attempts"], 3)
        self.assertEqual(attempts["voids"], [
            dict(attempt=number, reason=str(void), after_s=40, samples=void.samples, waited_s=waited)
            for number, waited in ((1, 60), (2, 120))])

    def test_only_contention_is_recorded_again(self):
        void = host.ContendedHost("contended host: test", [{}])
        for error in (subprocess.CalledProcessError(1, "adapter"), ValueError("bypassed media"), TimeoutError()):
            with self.subTest(error=error), self.assertRaises(type(error)) as raised:
                self.record(void, error, None)
            self.assertIs(raised.exception, error)
            shutil.rmtree(self.root / "work")
        # A voided attempt cannot leave a doctored reference for the next one.
        def tamper(source):
            (source / "video").write_text("doctored")
            return void
        with self.assertRaisesRegex(ValueError, "changed the stamped reference"):
            self.record(tamper, None)

    def test_contention_is_bounded(self):
        void = host.ContendedHost("contended host: test", [{}])
        with self.assertRaisesRegex(host.ContendedHost, "all 5 attempts"):
            self.record(*[void] * 5, None)
        shutil.rmtree(self.root / "work")
        # The host never falls quiet.
        with self.assertRaisesRegex(host.ContendedHost, "within 1800 s"):
            self.record(void, None, idle=lambda now: False)
        shutil.rmtree(self.root / "work")
        # It does after ten minutes, which the wait sits out.
        _, attempts, _ = self.record(void, None, idle=lambda now: now > 600)
        self.assertGreater(attempts["voids"][0]["waited_s"], 550)
        shutil.rmtree(self.root / "work")
        # The run has little left to lose.
        recorder = host.Recorder(5)
        recorder.lost_s = host.MAX_LOST_S - 140
        with self.assertRaisesRegex(host.ContendedHost, "within 100 s"):
            self.record(void, None, idle=lambda now: False, recorder=recorder)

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
                # Steps count from the scored window, after a 10 s baseline.
                steps = [int(step["at"].removesuffix("s")) for step in up["up"].get("steps", [])]
                self.assertEqual(steps[:1], [10] if steps else [])
                self.assertLess(max(steps, default=0), POLICY["duration_s"][name])

    def test_publication_requires_unchanged_complete_evidence(self):
        ready = {}
        for seed in SEEDS:
            path = self.root / SENDER.path / str(seed)
            path.mkdir(parents=True)
            for name in (*bundle.TRANSPORT, "timeline.jsonl", "comparison.mp4"):
                (path / name).write_text("test fixture")
            (path / "report.json").write_text(json.dumps(report()))
            voids = [dict(attempt=1, reason="contended host", samples=[{}])] if seed == 2 else []
            (path / "attempts.json").write_text(json.dumps(dict(attempts=len(voids) + 1, voids=voids)))
            ready[SENDER, seed] = bundle.fingerprint(path)

        with patch.object(bundle, "matrix", return_value=[SENDER]):
            result = bundle.index(self.root, ready)
            summary = result["cells"][str(SENDER.path)]
            self.assertEqual(summary["video.frames_received_pct"]["median"], 98)
            self.assertEqual(summary["audio.silence_pct"]["median"], 0)
            self.assertEqual(summary["startup.time_to_720p_ms"]["median"], 24253)
            self.assertEqual(result["attempts"], {str(SENDER.path): [1, 2, 1]})
            # A void cannot be left out of the count.
            (path / "attempts.json").write_text(json.dumps(dict(attempts=2, voids=[])))
            with self.assertRaisesRegex(ValueError, "unexplained attempts"):
                bundle.index(self.root, {**ready, (SENDER, seed): bundle.fingerprint(path)})
            (path / "adapter.json").write_text("{}")
            with self.assertRaisesRegex(ValueError, "changed evidence"):
                bundle.index(self.root, ready)
            (path / "comparison.mp4").unlink()
            with self.assertRaisesRegex(ValueError, "missing evidence"):
                bundle.index(self.root, ready)

    def test_webtransport_without_local_port(self):
        cell = Cell("moq-js-direct", SENDER.group, SENDER.scenario, SENDER.mode)
        self.manifest.update(adapter=cell.adapter, topology="direct-browser-server", transport="webtransport",
                             hop={"remote": PAIR["remote"]}, versions={"moq": transport.MOQ_REV, "chromium": "1.2.3"})
        del self.manifest["ice_pair"]
        self.verify(cell)
        self.manifest["hop"]["local"] = "192.0.2.1:1234"
        with self.assertRaisesRegex(ValueError, "expected media endpoint"):
            self.verify(cell)

    def present(self, cell, seed=1, observed=None, video=(5, 40), audio=(7,)):
        """Present a capture whose times count from the origin. Return its evidence and graded times."""
        size = dict(width=192, height=120)
        (self.root / "video.y4m").write_bytes(
            b"YUV4MPEG2 W192 H120 F30:1\n" + (b"FRAME\n" + bytes(192 * 120 * 3 // 2)) * len(video))
        write_wav(self.root / "audio.wav", np.zeros(960 * len(audio)))
        path = self.root / "timestamps.json"
        raw = dict(origin_ms=5000, video=[dict(capture_ms=5000 + at, **size) for at in video],
                   audio=[dict(sample=960 * i, capture_ms=5000 + at) for i, at in enumerate(audio)])
        path.write_text(json.dumps(raw))
        evidence = presentation.present(cell, seed, dict(receiver=dict(presentation=observed)) if observed else {}, self.root)
        log = json.loads(path.read_text())
        self.assertEqual(evidence.get("raw_timestamps", raw), raw)
        self.assertEqual([entry.keys() for entry in log["video"]], [entry.keys() for entry in raw["video"]])
        return evidence, [[entry["capture_ms"] - 5000 for entry in log[key]] for key in ("video", "audio")]

    def test_every_row_shares_the_plane(self):
        cells = {(cell.adapter, cell.mode): cell for cell in matrix()}.values()
        self.assertEqual(len(cells), 2 * len(ROWS))
        sources = Counter()
        for cell in cells:
            with self.subTest(adapter=cell.adapter, mode=cell.mode):
                native = cell.adapter.startswith("moq-native") or cell.adapter.split("-")[1] in ("pion", "str0m") or (
                    cell.adapter, cell.mode) == ("moq-js-direct", "sender")
                sources[cell.presentation] += 1
                if native:
                    evidence, (video, audio) = self.present(cell)
                    np.testing.assert_allclose(video, [200 / 6, 400 / 6], atol=1e-6)
                    self.assertEqual(audio, [37])
                    self.assertEqual(evidence["applied"]["audio_output_ms"], 30)
                    # A row that already delayed its media would be delayed twice.
                    with self.assertRaisesRegex(ValueError, "hand-off"):
                        self.present(cell, observed=BROWSER)
                else:
                    evidence, shown = self.present(cell, observed=BROWSER)
                    self.assertEqual(shown, [[5, 40], [7]])
                    self.assertEqual(evidence["observed"], BROWSER)
                    with self.assertRaisesRegex(ValueError, "missing the browser's"):
                        self.present(cell)
                self.assertEqual((evidence["plane"], evidence["source"]), ("user", "runner" if native else "browser"))
        self.assertEqual(sources, dict(runner=9, browser=9))

    def test_reference_display(self):
        cell = Cell("webrtc-str0m-p2p", SENDER.group, SENDER.scenario, SENDER.mode)
        tick = 50 / 3
        # A frame on a refresh takes it. One just after waits for the next. Frames sharing one stay ordered.
        _, (video, audio) = self.present(cell, video=(0, tick, tick + 0.1, 40, 41), audio=(3, 100))
        np.testing.assert_allclose(video, [tick, 2 * tick, 3 * tick, 4 * tick, 4 * tick + 0.001], atol=1e-6)
        self.assertEqual(audio, [33, 130])
        # Each seed meets the refresh at another point, a third of an interval apart.
        waits = [self.present(cell, seed, video=(0,))[1][0][0] - tick for seed in SEEDS]
        np.testing.assert_allclose(waits, [0, tick / 3, 2 * tick / 3], atol=1e-6)
        self.assertEqual(self.present(cell, video=(), audio=())[1], [[], []])
        # A delay would otherwise hide stamps from before the origin, or out of order.
        for bad in (dict(video=(-1, 40)), dict(video=(40, 40)), dict(audio=(-1,)), dict(audio=(7, 8))):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.present(cell, **bad)

    def test_browser_on_another_device(self):
        self.present(SENDER, observed={**BROWSER, "display_feedback_ms": 16.4, "scanout_ms": 0})
        self.present(SENDER, observed={**BROWSER, "display_feedback_ms": -3})
        self.present(SENDER, observed={**BROWSER, "playing_refresh_ms": None, "display_feedback_ms": None, "scanout_ms": 0, "decoded_frames": 0}, video=())
        for bad in (dict(refresh_ms=8.3), dict(playing_refresh_ms=33.3), dict(playing_refresh_ms=None), dict(refresh_ms=None), dict(audio_output_ms=10), dict(audio_output_ms=32),
                    dict(decoded_frames=3), dict(scanout_ms=0), dict(display_feedback_ms=16.4), dict(scanout_ms=16),
                    dict(display_feedback_ms=None, scanout_ms=0)):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.present(SENDER, observed={**BROWSER, **bad})

    def test_ladder_evidence_is_required(self):
        cell = Cell("webrtc-livekit-sfu", SENDER.group, SENDER.scenario, SENDER.mode)
        self.manifest.update(adapter=cell.adapter, topology="sfu", versions={"chromium": "1.2.3", "livekit": "1.2.3"})
        with self.assertRaisesRegex(ValueError, "missing simulcast"):
            self.verify(cell)


@unittest.skipUnless(sys.platform == "linux", "requires Linux schedstat")
class RunQueue(unittest.TestCase):
    """Starve only the code under test, on one core."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.log = Path(temp.name) / "host.jsonl"
        self.cpus = os.sched_getaffinity(0)
        self.addCleanup(os.sched_setaffinity, 0, self.cpus)

    def monitor(self, *prefix):
        """Monitor two processes that each want a full core, from once both have started."""
        script = ("import os, time; pid = os.fork(); print(flush=True); end = time.monotonic() + 1.5\n"
                  "while time.monotonic() < end: pass\n"
                  "if pid: os.wait()")
        with subprocess.Popen([*prefix, sys.executable, "-c", script], stdout=subprocess.PIPE,
                              start_new_session=True) as capture:
            try:
                for _ in range(2):
                    capture.stdout.readline()
                host.monitor(capture, self.log, 0)
            finally:
                try:
                    os.killpg(capture.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass

    def rows(self):
        return [json.loads(line) for line in self.log.read_text().splitlines()]

    def test_starved_from_outside(self):
        os.sched_setaffinity(0, {min(self.cpus)})
        if os.cpu_count() == 1:
            self.skipTest("requires a second core to lose")
        with self.assertRaisesRegex(host.ContendedHost, "waited"):
            self.monitor()
        # The published row carries the reason.
        self.assertGreater(self.rows()[-1]["max_wait"]["wait_ms"], host.MAX_WAIT_MS)

    def test_starved_by_itself(self):
        if len(self.cpus) == 1:
            self.skipTest("requires a second core to give up")
        self.monitor("taskset", "-c", str(min(self.cpus)))
        rows = self.rows()
        self.assertTrue(all(row["max_wait"]["wait_ms"] == 0 for row in rows))
        # It waited far past the limit all the same.
        self.assertGreater(max(proc["wait_s"] for row in rows for proc in row["processes"]), 10 * host.MAX_WAIT_MS / 1000)

    def scan(self, *windows, busy_ms=(6400,) * 4):
        """Feed one thread's cumulative (CPU, wait) in ms through 100 ms windows of a 64-core host."""
        clock = iter([(i * 10**8, sum(busy_ms[:i]) * 10**6) for i in range(len(windows) + 1)])
        reading = iter([[]] + [[(1, 1, *(ms * 10**6 for ms in window))] if window else [] for window in windows])
        # Pid 1 stands for a live thread nobody restricted.
        with (patch.object(host.Waits, "_clock", lambda _: next(clock)), patch.object(os, "cpu_count", return_value=64),
              patch.object(host.Waits, "_read", lambda _: next(reading)),
              patch.object(os, "sched_getaffinity", return_value=set(range(64)))):
            waits, peaks = host.Waits(1, 5), []
            for _ in windows:
                waits.scan()
                peaks.append(waits.take()["wait_ms"])
        return peaks

    def test_attribution(self):
        # A quiet capture's waits stay as they are, and each window counts alone.
        self.assertEqual(self.scan((10, 3), (20, 17), (30, 42)), [3, 14, 25])
        # A scan can miss a thread. A smaller reading is a new thread with a reused ID.
        self.assertEqual(self.scan((10, 50), None, (20, 51), (1, 2)), [50, 0, 1, 2])
        # Others ran for 10 ms in all, so they cannot explain a 30 ms wait.
        self.assertEqual(self.scan((40, 0), (80, 30), busy_ms=(45, 45)), [0, 0])
        # Others filled the host in the window where the wait began, then stopped.
        self.assertEqual(self.scan((10, 0), (20, 50), busy_ms=(6400, 10)), [0, 50])
        # The capture filled the host by itself.
        self.assertEqual(self.scan((6100, 30)), [0])
        with patch.object(os, "getpriority", side_effect=[0, 10]):
            self.assertEqual(self.scan((10, 30)), [0])


@unittest.skipUnless(sys.platform == "linux", "requires Linux namespaces")
class Netns(unittest.TestCase):
    """Run the fixture roles, or raw datagrams, over the kernel's own queues."""

    def capture(self, cell=SENDER, seed=1, profile=None, **bend):
        """Capture with one bent observation. Return the evidence folder and supervisor log."""
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        source, work = root / "source", root / "work"
        source.mkdir()
        work.mkdir()
        executable = root / "adapters" / cell.adapter / "run"
        executable.parent.mkdir(parents=True)
        executable.symlink_to(FIXTURES / "av")
        self.log = root / "log"
        with (patch.object(transport, "ROOT", root), patch.dict(os.environ, AV_FIXTURE=json.dumps(bend)),
              # Fixture runs publish no scores, so they do not need an idle host.
              patch.dict(POLICY, warmup_s=0.5, min_idle_pct=0), patch.object(host, "MAX_WAIT_MS", math.inf),
              self.log.open("w") as log,
              patch.object(transport.subprocess, "Popen", lambda *args, popen=subprocess.Popen, **options:
                           popen(*args, stderr=log, **options)),
              patch.object(Cell, "profile", lambda *_, original=Cell.profile: profile or original(cell, seed))):
            pins = transport.capture(cell, seed, source, work)
        self.assertEqual(list(pins.values()), ["145.0.0.1"])
        self.timestamps, self.presentation = (json.loads((work / name).read_text())
                                              for name in ("timestamps.json", "evidence/presentation.json"))
        return json.loads((work / "evidence/impairment.report.json").read_text())

    def test_both_modes(self):
        # The fixture also requires isolated loopbacks and no route but the veth.
        for cell, seed in ((SENDER, 2), (RECEIVER, 3)):
            with self.subTest(mode=cell.mode):
                actual = self.capture(cell, seed)
                self.assertEqual((actual["backend"], actual["profile"], actual["seed"]), ("linux-netem", "low-bw", seed))
                self.assertTrue(actual["verdict"]["byte_floor"])
                self.assertGreaterEqual(actual[cell.direction]["bytes"], actual["verdict"]["encoded_bytes"])
                for direction in ("up", "down"):
                    queue = actual["snapshots"][-1][direction]["qdiscs"][1]
                    self.assertEqual((queue["options"]["seed"], queue["options"]["delay"]["delay"]), (seed, 0.04))

    def test_one_plane(self):
        """Hand-off times reach the grader delayed exactly once, and a browser's untouched."""
        for adapter in ("webrtc-chrome-p2p", "webrtc-pion-p2p", "webrtc-str0m-p2p"):
            with self.subTest(adapter=adapter):
                self.capture(Cell(adapter, SENDER.group, SENDER.scenario, "sender"), adapter=adapter)
                origin = self.timestamps["origin_ms"]
                shown = [entry["capture_ms"] - origin for key in ("video", "audio") for entry in self.timestamps[key]]
                native = self.presentation["source"] == "runner"
                self.assertEqual(native, adapter != "webrtc-chrome-p2p")
                for actual, expected in zip(shown, (200 / 6, 400 / 6, 37) if native else (5, 40, 7), strict=True):
                    self.assertAlmostEqual(actual, expected, 5)
        with self.assertRaisesRegex(ValueError, "invalid presentation time"):
            self.capture(Cell("webrtc-pion-p2p", *(SENDER.group, SENDER.scenario), "sender"),
                         adapter="webrtc-pion-p2p", shown=[-5, 40])

    def test_bent_observations(self):
        for reason, bend in (("bypassed", dict(inflate=2.5)), ("different ICE pairs", dict(remote="127.0.0.1:9")),
                             ("disagree on origin_ms", dict(skew=1))):
            with self.subTest(reason=reason), self.assertRaisesRegex(ValueError, reason):
                self.capture(**bend)
        for origin in (0, 1e15):
            with self.subTest(origin=origin), self.assertRaises(subprocess.CalledProcessError):
                self.capture(origin_ms=origin)
            self.assertIn("not on the capture's monotonic clock", self.log.read_text())

    def test_anchored_steps(self):
        cell = Cell(SENDER.adapter, "bufferbloat", "cellular-step", "sender")
        profile = cell.profile(1).replace('"10s"', '"300ms"').replace('"20s"', '"600ms"')
        actual = self.capture(cell, profile=profile, seconds=1.4)
        for step, at, rate in zip(actual["steps"], (300, 600), (500_000, 2_000_000), strict=True):
            self.assertEqual((step["at_ms"], step["bits_per_second"]), (at, rate))
            self.assertAlmostEqual(step["scheduled_ms"], actual["origin_ms"] + 500 + at)
            self.assertGreaterEqual(step["applied_ms"], step["scheduled_ms"])
        rates = [snap["up"]["qdiscs"][2]["options"]["rate"] * 8 for snap in actual["snapshots"]]
        self.assertEqual(rates, [2_000_000, 500_000, 2_000_000, 2_000_000])
        for reason, bend in (("before 2 impairment steps", dict(seconds=0.2)),
                             ("before 1 impairment steps", dict(seconds=0.95)),
                             ("no traffic after the last impairment step", dict(seconds=0.95, linger=0.5))):
            with self.subTest(reason=reason):
                with self.assertRaises(subprocess.CalledProcessError):
                    self.capture(cell, profile=profile, **bend)
                self.assertIn(reason, self.log.read_text())

    def test_unsupported_profiles(self):
        good = dict(delay="1ms", rate=dict(bits_per_second=1_000_000, burst=1500, queue="100ms"))
        link = Mock()
        netns.impair(link, good, 1)
        for bad in (dict(reorder=0.1), dict(jitter="1ms"), dict(jitter="1ms", jitter_model="uniform"),
                    dict(rate=dict(bits_per_second=1_000_000)), dict(batch=dict(count=5)),
                    dict(steps=[dict(at="1s", loss=1.0)]), dict(rate={**good["rate"], "queue": "1ms"}),
                    dict(rate={**good["rate"], "burst": 1000}), dict(loss=2), dict(delay=1)):
            with self.subTest(bad=bad), self.assertRaises((ValueError, TypeError)):
                netns.impair(link, {**good, **bad}, 1)
        with self.assertRaisesRegex(ValueError, "need a rate"):
            netns.impair(link, dict(steps=[dict(at="1s", bits_per_second=1)]), 1)

    def test_kernel_queues(self):
        output = subprocess.check_output([*netns.UNSHARE, sys.executable, FIXTURES / "queue"],
                                         env={**os.environ, "PYTHONPATH": str(FIXTURES.parents[1])})
        actual = json.loads(output)
        for cell in matrix():
            if cell.adapter != SENDER.adapter or cell.scenario == "clean":
                continue
            with self.subTest(cell=cell):
                config = tomllib.loads(cell.profile(3))[cell.direction]
                rates = [config["rate"], *config.get("steps", ())]
                phases = actual["profiles"][f"{cell.scenario}/{cell.mode}"]
                for (segment, path, bottleneck), rate in zip(phases, rates, strict=True):
                    options = path["options"]
                    self.assertEqual((segment["kind"], path["kind"], options["seed"]), ("tbf", "netem", 3))
                    self.assertEqual(options.get("delay", {}).get("delay", 0), netns.duration(config.get("delay", "0s")))
                    self.assertEqual(options.get("delay", {}).get("jitter", 0), netns.duration(config.get("jitter", "0s")))
                    self.assertAlmostEqual(options.get("loss-random", {}).get("loss", 0), config.get("loss", 0), 6)
                    held = bottleneck["options"]
                    if "batch" in config:
                        self.assertEqual(held["rate"]["rate"] * 8, rate["bits_per_second"])
                        self.assertEqual((held["slot"]["packets"], held["slot"]["min-delay"], held["slot"]["max-delay"]),
                                         (5, 0.02, 0.02))
                    else:
                        self.assertEqual(held["rate"] * 8, rate["bits_per_second"])
                        # tc reports the queue without the one frame in the bucket.
                        frame = netns.FRAME * 8 / rate["bits_per_second"]
                        self.assertAlmostEqual(held["lat"] / 1e6 + frame, netns.duration(config["rate"]["queue"]), 3)
        for name in ("tbf", "batch"):
            with self.subTest(step=name):
                self.assertGreater(actual[name]["held"], 40)
                self.assertEqual(actual[name]["order"], list(range(80)))
        # The token bucket drains its backlog of 1042-byte frames at the new 1 Mbit/s.
        self.assertAlmostEqual(actual["tbf"]["last_s"], actual["tbf"]["held"] * 1042 * 8 / 1e6, delta=0.05)
        # Full 1514-byte frames pass, and the backlog behind the first waits at most 100 ms.
        self.assertGreater(actual["queue"]["count"], 1)
        self.assertLess(actual["queue"]["wait_s"], 0.1 + 0.02)
        self.assertEqual(actual["jitter"], list(range(300)))
        self.assertEqual(actual["neighbors"], [["PERMANENT"], ["PERMANENT"]])
        self.assertEqual(actual["unsolicited"], 0)
        first, again, other = actual["losses"]
        self.assertTrue(first)
        self.assertEqual(first, again)
        self.assertNotEqual(first, other)
        self.assertEqual(actual["gso"], first)


if __name__ == "__main__":
    unittest.main()
