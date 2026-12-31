"""Exercise both rows through the runner boundary offline, with a short stream."""

import itertools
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
from adapters.live_slots import live_slot, pool_size
from grader.audio import read_wav
from grader.grade import clocks
from grader.stamp import stamp
from grader.y4m import Video, decode
from runner import host, transport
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
        observed = adapter.ladder(catalog)
        self.assertEqual([entry["name"] for entry in observed["catalog_renditions"]], ["video/low", "0.avc3"])
        self.assertNotIn("active_renditions", observed)
        self.assertEqual(adapter.ladder(catalog, final), dict(active_renditions=[
            dict(name="video/low", frames_sent=3, bytes_sent=9)]))


def envelope(kind, command, media=None, version=1, **payload):
    """A `--metrics` line as moq#14762 writes it."""
    schema = dict(version=version, command=command, session=dict(startedMs=890.5),
                  transport=dict(kind="quic", version="moq-lite-07", peerImplementation="moq-relay/0.23"))
    return dict(schema=schema | (dict(media=media) if media else {}), type=kind, **payload)


class Metrics(unittest.TestCase):
    # One playback as either CLI writes it. Unix times are today's size, where a double's milliseconds
    # still resolve a microsecond.
    CLOCK = 1_796_506_617_231_967
    LEGACY = [
        dict(type="frame", index=0, pts=33_333, wall=CLOCK + 50_001, at=50_123, width=320, height=180),
        dict(type="manifest", moq="0.22.12", implementation="moq", start=CLOCK - 7, transport="quic",
             version="moq-lite-07", peer_implementation="moq-relay/0.23", clock=CLOCK,
             video=dict(rendition="video/low", codec="avc1.42c00d", decoder="kodecs-h264", renditions=[], frames=1),
             audio=dict(rendition="audio", codec="opus", decoder="opus", sample_rate=48000, channels=2,
                        start=CLOCK + 1, at=1, frames=96000, skips=1, trimmed=2_667, underruns=0, accelerated=5_001)),
    ]

    def versioned(self):
        frame, manifest = self.LEGACY
        audio = {key: value for key, value in manifest["audio"].items() if key != "sample_rate"}
        audio |= dict(sampleRate=48000) | {key: audio[key] / 1000 for key in ("start", "at", "trimmed", "accelerated")}
        media = dict(moq="0.22.12", implementation="moq", start=manifest["start"] / 1000, clock=self.CLOCK / 1000,
                     video=manifest["video"], audio=audio)
        times = {key: frame[key] / 1000 for key in ("pts", "wall", "at")}
        return [envelope("frame", "play", index=0, width=320, height=180, **times),
                envelope("sample", "play", at=1.5, outputLatency=20.0),
                envelope("summary", "play", media, status="ok")]

    def playback(self, records):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "metrics.ndjson"
            path.write_text("".join(json.dumps(record) + "\n" for record in records))
            return adapter.playback(path)

    def test_both_schemas_read_the_same(self):
        frame, manifest = self.LEGACY
        for records in (self.LEGACY, self.versioned()):
            shown, played = self.playback(records)
            self.assertEqual(shown, [frame])
            self.assertEqual(played, manifest)

    def test_rejects_unknown_versions_and_truncated_files(self):
        with self.assertRaisesRegex(ValueError, "schema version 2"):
            adapter.metric(json.dumps(envelope("frame", "play", version=2, pts=1.0)))
        for records in ([], self.LEGACY[:1], self.versioned()[:-1], [envelope("summary", "play", status="error")]):
            with self.assertRaisesRegex(ValueError, "do not end"):
                self.playback(records)

    def test_null_optional_summary_fields_are_not_converted(self):
        record = dict(type="summary", status="ok", schema=dict(version=1, media=dict(start=1.0, clock=None, audio=None),
                                                               transport=None))
        manifest = adapter.metric(json.dumps(record))
        self.assertIsNone(manifest["clock"])
        self.assertIsNone(manifest["audio"])

    def test_failed_summary_is_not_a_manifest(self):
        record = envelope("summary", "play", dict(start=1.0), status="error")
        self.assertEqual(adapter.metric(json.dumps(record))["type"], "summary")

    def test_aborted_summary_is_a_complete_manifest(self):
        record = envelope("summary", "play", dict(start=1.0), status="aborted")
        self.assertEqual(adapter.metric(json.dumps(record))["type"], "manifest")

    def test_relay_alpn_must_match_client_transport(self):
        adapter.verify_relay_transport("quic", "quic")
        with self.assertRaisesRegex(ValueError, "accepted quic.*negotiated webtransport"):
            adapter.verify_relay_transport("quic", "webtransport")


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

        for delay, versioned in itertools.product((15, 33), (False, True)):
            with self.subTest(delay=delay, versioned=versioned):
                pts = 100_000 + delay * 1000
                begin = dict(type="start", clock=900_000, pts=pts)
                frame = dict(type="frame", index=0, width=192, height=120, pts=pts, wall=1_100_000)
                played = dict(type="manifest", start=900_000, clock=900_000,
                              video=dict(codec="avc1.42c020", decoder="kodecs-h264"),
                              audio=dict(start=1_100_000, codec="opus", decoder="opus"))
                if versioned:
                    begin = envelope("start", "import", clock=900.0, pts=pts / 1000)
                    frame = envelope("frame", "play", index=0, width=192, height=120, pts=pts / 1000, wall=1100.0)
                    media = dict(start=900.0, clock=900.0, video=played["video"], audio=played["audio"] | dict(start=1100.0))
                    played = envelope("summary", "play", media, status="ok")
                self.metrics.write_text(json.dumps(begin) + "\n")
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
        for record in (dict(type="start", pts=0), envelope("start", "import", pts=0.0)):
            self.metrics.write_text(json.dumps(record) + "\n")
            with self.assertRaisesRegex(ValueError, "wall clock"):
                adapter.playback_start(self.publisher)

    def test_keeps_fractional_milliseconds(self):
        self.metrics.write_text(json.dumps(envelope("start", "import", clock=1796506617231.967, pts=33.333)) + "\n")
        self.assertEqual(adapter.playback_start(self.publisher), 1796506617265300)


class LatencyBudget(unittest.TestCase):
    def test_runtime_bounds_are_required_and_exact(self):
        manifest = {"latency_budget": {"applied_min_ms": 200, "applied_max_ms": 1000}}
        self.assertEqual(adapter.latency_budget(manifest, 200, 1000),
                         dict(requested_min_ms=200, requested_max_ms=1000,
                              applied_min_ms=200, applied_max_ms=1000))
        with self.assertRaisesRegex(ValueError, "runtime latency bounds"):
            adapter.latency_budget({}, 200, 1000)
        with self.assertRaisesRegex(ValueError, "disagree"):
            adapter.latency_budget(manifest, 500, 1000)

    def test_play_uses_fixed_or_bounded_auto_delay(self):
        args = SimpleNamespace(min_latency_ms=200, max_latency_ms=1000, output_video=Path("video.y4m"))
        with patch.object(adapter, "moq", return_value=None) as launch:
            adapter.play(args, object(), Path("work"), ())
        command = launch.call_args.args[4:]
        self.assertEqual(command[:5], ("play", "--delay", "auto", "--delay-min", "200ms"))
        self.assertEqual(command[5:7], ("--delay-max", "1000ms"))

        args.min_latency_ms = args.max_latency_ms = 500
        with patch.object(adapter, "moq", return_value=None) as launch:
            adapter.play(args, object(), Path("work"), ())
        self.assertEqual(launch.call_args.args[4:7], ("play", "--delay", "500ms"))

    def test_bounds_reject_inverted_or_oversized_requests(self):
        for bounds in ((1001, 1000), (0, 10001)):
            with self.subTest(bounds=bounds), self.assertRaises(ValueError):
                adapter.validate_latency_bounds(*bounds)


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
        cls.enterClassContext(patch.object(host, "MAX_WAIT_MS", math.inf))
        # These smoke captures intentionally run without a scored wire series.
        # A descheduled sampler must not invalidate a real measurement contract.
        cls.enterClassContext(patch.object(transport, "WIRE_GAP_MS", math.inf))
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
            with live_slot("native"):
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
        with ThreadPoolExecutor(min(len(cells), pool_size("native"), 8)) as pool:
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
        report = work / "impaired/moq-impaired/report.out"
        killed = False

        def sample(waits):
            nonlocal killed
            snapshot = host.sample(waits)
            if not killed and report.exists():
                line, newline, _ = report.read_text().partition("\n")
                if newline and json.loads(line)["renditions"]["video/mid"]["frames"] > 0:
                    exporter, = [child for child in psutil.Process(waits.root).children(recursive=True)
                                 if "video/mid" in child.cmdline()]
                    exporter.kill()
                    killed = True
            return snapshot

        cell = Cell("moq-native-relay", "bufferbloat", "clean", "sender")
        with (live_slot("native"), patch.object(transport, "launch", partial(transport.launch, sample=sample)),
              patch.dict(POLICY, duration_s={"clean": 6}),
              self.assertRaises(subprocess.CalledProcessError)):
            capture(cell, 1, self.root / "long", work, keep_failed=True)
        self.assertTrue(killed)
        stderr = (work / "evidence/stderr.log").read_text()
        self.assertIn("video/mid exporter exited before clip end", stderr)
        relay = (work / "peer/relay.log").read_text()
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
