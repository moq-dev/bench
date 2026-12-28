"""Exercise both rows through the runner boundary offline, with a short stream."""

import json
import math
import os
import subprocess
import tempfile
import tomllib
import unittest
import wave
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np
import psutil
import tomli_w

import adapter
from adapters.live_slots import COUNT, live_slot
from grader.audio import read_wav
from grader.grade import clocks
from grader.stamp import stamp
from grader.y4m import Video, decode
from runner import host, netns, transport
from runner.matrix import POLICY, Cell
from runner.netns import duration
from runner.transport import capture

GROUPS = {"clean": "bufferbloat", "cellular-step": "bufferbloat", "low-bw": "livetok-parity"}


class RelayDiagnostics(unittest.TestCase):
    def test_failure_after_bind_preserves_the_relay_log(self):
        with tempfile.TemporaryDirectory() as directory:
            work = Path(directory)
            with self.assertRaisesRegex(RuntimeError, "capture failed"), ExitStack() as stack:
                relay = adapter.Relay(stack, work, adapter.TOOLS / "bin/moq-relay", "127.0.0.1",
                                      web_ip="127.0.0.1")
                self.assertTrue(relay.pin)
                raise RuntimeError("capture failed")
            self.assertIsNotNone(relay.child.returncode)
            log = (work / "relay.log").read_text()
            self.assertIn("listening", log)


class Clock(unittest.TestCase):
    def test_wall_step(self):
        self.assertEqual(adapter.monotonic(1500, [(1000, 10), (2000, 1010)]), 510)
        with self.assertRaisesRegex(ValueError, "wall clock stepped"):
            adapter.monotonic(1500, [(1000, 10), (2000, 990)])


class Hop(unittest.TestCase):
    def test_listener_selects_the_dial(self):
        with tempfile.TemporaryDirectory() as directory:
            args = SimpleNamespace(control_dir=Path(directory), local_ip="10.231.0.1")
            local, remote = "10.231.0.1:40000", "10.231.0.2:4443"
            adapter.publish(args.control_dir / "accepted.json", dict(remote=local, local=remote))
            other = "UNCONN 0 0 10.231.0.1:40001 0.0.0.0:*\n"
            own = f"UNCONN 0 0 {local} 0.0.0.0:*\n"
            with (patch.object(adapter, "session", return_value=dict(address=remote)),
                  patch.object(subprocess, "check_output", return_value=other + own) as sockets):
                self.assertEqual(adapter.hop(args, None), dict(local=local, remote=remote))
                for table in (other, own + own):
                    sockets.return_value = table
                    with self.assertRaisesRegex(ValueError, "listener saw"):
                        adapter.hop(args, None)


class Ladder(unittest.TestCase):
    def test_report_subscription(self):
        # Drive the two clocks independently of the real exporter pipes. A
        # second write by one exporter must not stand in for the other.
        for silent in (False, True):
            with self.subTest(silent=silent), ExitStack() as stack:
                control = Path(stack.enter_context(tempfile.TemporaryDirectory()))
                signal = control / "report-ready"
                exporters = {}
                for rung in ("video/low", "video/mid"):
                    read, write = os.pipe()
                    stack.callback(os.close, write)
                    stream = stack.enter_context(os.fdopen(read, "rb"))
                    exporters[rung] = SimpleNamespace(pid=os.getpid(), stdout=stream, write=write)
                low, mid = exporters.values()
                clocks = {}

                def arm(fd, *, flags, initial):
                    clocks[initial] = fd

                def events():
                    for source in (low, low, None if silent else mid):
                        self.assertFalse(signal.exists())
                        if source:
                            os.write(source.write, b"frame")
                            yield [source.stdout.fileno()], [], []
                        else:
                            yield [clocks[1]], [], []
                    self.assertTrue(signal.exists())
                    yield [clocks[2]], [], []

                with (patch.object(os, "timerfd_settime", arm),
                      patch.object(adapter.select, "select", side_effect=events())):
                    adapter.watch_demand(exporters, dict(origin_ms=0, last_frame_ms=2000), control)

    def test_reports_only_what_was_sent(self):
        catalog = {"video": {"renditions": {
            "0.avc3": dict(codec="avc3.42c020", codedWidth=1280, codedHeight=720),
            "video/low": dict(codec="avc3.42c00d", codedWidth=320, codedHeight=180)}}}
        final = {"renditions": {"0.avc3": dict(bitrate=1), "video/low": dict(frames=3, bytes=9)}}
        observed = adapter.ladder(final, catalog)
        self.assertEqual([entry["name"] for entry in observed["catalog_renditions"]], ["video/low", "0.avc3"])
        self.assertEqual(observed["active_renditions"], [dict(name="video/low", frames_sent=3, bytes_sent=9)])


class Estimates(unittest.TestCase):
    def test_reads_the_listeners_own_rates(self):
        log = ("TRACE moq::inbound: inbound send estimate session=0 rate=None\n"
               "TRACE moq::inbound: inbound send estimate session=0 rate=Some(Rate(700000))\n")
        self.assertEqual(adapter.estimates(log), [700000])
        with self.assertRaisesRegex(ValueError, "no send estimate"):
            adapter.estimates(log.splitlines()[0])


class PlaybackStart(unittest.TestCase):
    def setUp(self):
        self.work = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.publisher = SimpleNamespace(path=self.work / "publisher.log", child=SimpleNamespace(poll=lambda: None))
        self.metrics = self.work / "start.ndjson"

    def test_scheduling_delay_after_subscription(self):
        # Subscription at 1000 ms wall time (100 ms monotonic), then a delay before playback.
        self.enterContext(patch.object(adapter, "now", return_value=(2000, 1100)))
        args = SimpleNamespace(control_dir=self.work, relay=False, output_video=self.work / "video.y4m",
                               output_audio=self.work / "audio.wav", timestamps_out=self.work / "timestamps.json")
        args.output_video.write_bytes(b"YUV4MPEG2 W192 H120 F30:1\nFRAME\n" + bytes(192 * 120 * 3 // 2))
        with wave.open(str(self.work / "stereo.wav"), "wb") as audio:
            audio.setparams((2, 2, 48000, 0, "NONE", ""))
            audio.writeframes(bytes(4))

        def receive():
            adapter.received(args, SimpleNamespace(wait=lambda: None), self.work, [(900, 0)])
            return json.loads(args.timestamps_out.read_text())["origin_ms"]

        for delay in (15, 33):
            with self.subTest(delay=delay):
                pts = 100_000 + delay * 1000
                self.metrics.write_text(json.dumps(dict(type="start", clock=900_000, pts=pts)) + "\n")
                frame = dict(index=0, width=192, height=120, pts=pts, wall=1_100_000)
                played = dict(clock=900_000, video=dict(codec="avc1.42c020", decoder="kodecs-h264"),
                              audio=dict(start=1_100_000, codec="opus", decoder="opus"))
                (self.work / "metrics.ndjson").write_text(json.dumps(frame) + "\n" + json.dumps(played) + "\n")

                # The subscription origin trips the guard at 15 ms but silently passes one frame early at 33 ms.
                adapter.publish(self.work / "origin.json", dict(origin_ms=100))
                if delay == 15:
                    message = "picture count=1, first picture age=15.000 ms, max drift=15.000 ms"
                    with self.assertRaisesRegex(ValueError, message):
                        receive()
                else:
                    self.assertEqual(receive(), 100)

                adapter.start(args, self.publisher)
                self.assertEqual(receive(), 100 + delay)

    def test_exit_with_incomplete_record(self):
        self.metrics.write_text('{"type":"start","pts":0,"clock":900000}')
        self.publisher.child.poll = lambda: 1
        self.publisher.tail = lambda: "stopped"
        with self.assertRaisesRegex(RuntimeError, "publisher exited"):
            adapter.playback_start(self.publisher)

    def test_rejects_start_without_wall_clock(self):
        self.metrics.write_text('{"type":"start","pts":0}\n')
        with self.assertRaisesRegex(ValueError, "wall clock"):
            adapter.playback_start(self.publisher)


class Decoded(unittest.TestCase):
    def frames(self, *sizes):
        return [dict(index=index, width=width, height=height) for index, (width, height) in enumerate(sizes)]

    def video(self, frames, width=1280, height=720):
        return type("Y4M", (SimpleNamespace,), {"__len__": lambda self: frames})(width=width, height=height)

    def test_scaled_pictures_keep_their_decoded_size(self):
        sizes = [(320, 180), (640, 360), (1280, 720)]
        self.assertEqual(adapter.decoded(self.frames(*sizes), self.video(3), True), sizes)

    def test_rejects_what_cannot_be_matched(self):
        whole = self.frames((1280, 720), (320, 180))
        with self.assertRaisesRegex(ValueError, "do not match"):
            adapter.decoded(whole, self.video(3), True)
        with self.assertRaisesRegex(ValueError, "do not match"):
            adapter.decoded(whole[::-1], self.video(2), True)
        with self.assertRaises(KeyError):
            adapter.decoded([whole[0], dict(index=1)], self.video(2), True)
        with self.assertRaisesRegex(ValueError, "tops out"):
            adapter.decoded(whole, self.video(2, 640, 360), True)


class ShortCell(Cell):
    def profile(self, seed):
        """Drop the rate at 2 s and restore it at 4 s, a fifth of the real scenario's times."""
        profile = super().profile(seed)
        if self.scenario != "cellular-step":
            return profile
        data = tomllib.loads(profile)
        for step in data[self.direction]["steps"]:
            step["at"] = f"{duration(step['at']) / 5:g}s"
        return tomli_w.dumps(data)


class Live(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # Nothing here is graded, so it needs no benchmark lock, idle host or warmup.
        cls.enterClassContext(patch.dict(POLICY, warmup_s=0, min_idle_pct=0))
        cls.enterClassContext(patch.multiple(host, STEAL_LIMIT_MS=math.inf, OUTSIDE_LIMIT_MS=math.inf))
        cls.enterClassContext(patch.object(netns, "STEP_LATE_MS", 1000))
        cls.root = Path(cls.enterClassContext(tempfile.TemporaryDirectory()))
        for name, seconds in (("source", 2), ("long", 6)):
            raw = cls.root / f"{name}.y4m"
            subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i",
                            f"testsrc2=size=1280x720:rate=30:duration={seconds}", raw], check=True)
            stamp(Video(raw), 10000 * np.sin(np.arange(48000 * seconds) * 0.1), cls.root / name)

        # Set all durations before starting workers. The runner reads the same policy
        # both when it launches a capture and when it verifies its counters.
        clips = {"cellular-step": "long", "clean": "source", "low-bw": "source"}
        POLICY["duration_s"] = {scenario: len(Video(cls.root / name / "video.y4m")) / 30
                                for scenario, name in clips.items()}

        def record(cell):
            work = cls.root / f"{cell.adapter}-{cell.scenario}-{cell.mode}"
            work.mkdir()
            with live_slot():
                try:
                    capture(cell, 1, cls.root / clips[cell.scenario], work)
                except Exception as error:
                    error.add_note(str(cell))
                    raise

        cells = [ShortCell(row, GROUPS[scenario], scenario, mode)
                 for scenario, rows in (("cellular-step", ("moq-native-relay",)),
                                        ("low-bw", ("moq-native-direct",)),
                                        ("clean", ("moq-native-direct", "moq-native-relay")))
                 for row in rows for mode in ("sender", "receiver")]
        with ThreadPoolExecutor(COUNT) as pool:
            captures = {cell: pool.submit(record, cell) for cell in cells}
        for future in captures.values():
            future.result()

    def captured(self, row, scenario, mode):
        work = self.root / f"{row}-{scenario}-{mode}"
        video, audio = Video(work / "video.y4m"), read_wav(work / "audio.wav")
        shown, _ = clocks(work / "timestamps.json", len(video), len(audio))
        # The adapter logs hand-off. Only the runner adds the display and speaker.
        raw = json.loads((work / "evidence/presentation.json").read_text())["raw_timestamps"]
        player = json.loads((work / "evidence/adapter.json").read_text())["player"]
        self.assertEqual(len(raw["video"]), player["video"]["frames"])
        self.assertLess(raw["video"][0]["capture_ms"], shown[0].capture_ms + raw["origin_ms"])
        frames = [decode(video, index) for index in range(len(video))]
        return frames, audio, shown, json.loads((work / "evidence/adapter.json").read_text())

    def test_clean(self):
        for row in ("moq-native-direct", "moq-native-relay"):
            for mode in ("sender", "receiver"):
                with self.subTest(row=row, mode=mode):
                    frames, audio, shown, manifest = self.captured(row, "clean", mode)
                    # A busy host may cost late frames, which only the Clean gate grades.
                    self.assertEqual(frames, sorted(set(frames)))
                    self.assertEqual(frames[-1], 59)
                    self.assertEqual({entry[1:] for entry in shown}, {(1280, 720)})
                    self.assertGreaterEqual(len(audio), 96000)
                    self.assertGreater(np.max(audio), 0)
                    self.assertEqual(manifest["topology"], row.rsplit("-", 1)[1])
                    self.assertEqual(manifest["h264_profile"], manifest["player"]["video"]["codec"].split(".")[1].lower())
                    self.assertGreater(manifest["audio_bitrate_bps"], 0)
                    if row == "moq-native-relay" and mode == "sender":
                        self.assertEqual(len(manifest["ladder"]["active_renditions"]), 3)

    def test_killed_exporter(self):
        """Kill one real exporter after its rung has sent frames, before the clip ends."""
        work = self.root / "killed"
        work.mkdir()
        report = work / "moq-impaired/report.out"
        killed = False

        def sample(running):
            nonlocal killed
            snapshot = host.sample(running)
            if not killed and report.exists():
                line, newline, _ = report.read_text().partition("\n")
                if newline and json.loads(line)["renditions"]["video/mid"]["frames"] > 0:
                    exporter, = [child for child in psutil.Process(running.pid).children(recursive=True)
                                 if "video/mid" in child.cmdline()]
                    exporter.kill()
                    killed = True
            return snapshot

        cell = Cell("moq-native-relay", "bufferbloat", "clean", "sender")
        with (live_slot(), patch.object(transport, "launch", partial(transport.launch, sample=sample)),
              patch.dict(POLICY, duration_s={"clean": 6}),
              self.assertRaises(subprocess.CalledProcessError)):
            capture(cell, 1, self.root / "long", work, keep_failed=True)
        self.assertTrue(killed)
        stderr = (work / "evidence/stderr.log").read_text()
        self.assertIn("video/mid exporter exited before clip end", stderr)
        relay = (work / "relay.log").read_text()
        self.assertIn("listening", relay)
        self.assertIn(relay, stderr)

    def test_drain(self):
        """The publisher must outlive what a slow link still queues when its files end."""
        for mode in ("sender", "receiver"):
            with self.subTest(mode=mode):
                frames, audio, _, _ = self.captured("moq-native-direct", "low-bw", mode)
                self.assertEqual(frames[-1], 59)
                self.assertGreaterEqual(len(audio), 96000)

    def test_rendition_switch(self):
        """The player's own ABR changes rendition, and every picture keeps the size it was decoded at."""
        for mode in ("sender", "receiver"):
            with self.subTest(mode=mode):
                frames, _, shown, manifest = self.captured("moq-native-relay", "cellular-step", mode)
                evidence = self.root / f"moq-native-relay-cellular-step-{mode}/evidence"
                pids = json.loads((evidence / "impairment.report.json").read_text())["pids"]
                samples = (evidence / "host.jsonl").read_text().splitlines()
                trees = [{p["ns_pid"]: p for p in json.loads(line)["processes"]} for line in samples]
                server = manifest["peer"]["server_pid"]
                tree = next(t for t in trees if {server, *pids.values()} <= t.keys())
                self.assertEqual(tree[server]["name"], "moq-relay")
                self.assertEqual(tree[server]["ppid"], tree[pids["peer"]]["pid"])
                self.assertEqual(frames, sorted(set(frames)))
                rungs = {(entry["width"], entry["height"]) for entry in manifest["ladder"]["catalog_renditions"]}
                sizes = {entry[1:] for entry in shown}
                self.assertGreater(len(sizes), 1)
                self.assertLessEqual(sizes, rungs)
                self.assertIn((320, 180), sizes)
                video = Video(self.root / f"moq-native-relay-cellular-step-{mode}" / "video.y4m")
                for index, entry in enumerate(shown):
                    if entry[1:] == (320, 180):
                        # The grader requires bilinear: a straight line across the 4 pixels between 2 decoded ones.
                        luma = video[index][:1280 * 720].reshape(720, 1280)[48:, 2:-2].reshape(672, 319, 4)
                        # Rounding once per axis bends it by up to 4. Bicubic bends this source far more.
                        self.assertLessEqual(np.abs(np.diff(luma.astype(int), 2)).max(), 4)


if __name__ == "__main__":
    unittest.main()
