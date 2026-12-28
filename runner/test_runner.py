"""Negative contracts plus live captures across real network namespaces."""

import io
import json
import math
import os
import signal
import subprocess
import sys
import tempfile
import time
import tomllib
import unittest
from contextlib import nullcontext
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock, patch

import numpy as np

from grader.perceptual import DNSMOS_MODEL
from grader.audio import write_wav
from . import bundle, host, netns, presentation, supervisor, transport
from grader.report import EPOCH, SCHEMA_VERSION
from .matrix import Cell, GROUPS, POLICY, ROWS, SCENARIOS, SEEDS, matrix, scenario_budget
from .testing import Folder, in_netns, on_linux, receipts
from .voice import network
from .voice.matrix import VOICE_ROWS, VoiceCell, voice_profiles
from .quick import collect_metrics, render_summary, select_plan

SENDER = Cell("webrtc-chrome-p2p", "livetok-parity", "low-bw", "sender")
RECEIVER = Cell("webrtc-chrome-p2p", "livetok-parity", "low-bw", "receiver")
FIXTURES = Path(__file__).resolve().parent / "fixtures"
# What headless Chromium reports for two frames.
BROWSER = dict(refresh_ms=16.6, playing_refresh_ms=16.7, scanout_ms=16.6, display_feedback_ms=-0.2, audio_output_ms=30, decoded_frames=2)
CANVAS = dict(BROWSER, display_feedback_ms=None, speaker_withdrawn_ms=0)
PAIR = dict(local="10.231.0.1:4567", remote="10.231.0.2:4444")
# What a native row reports in place of the browser's defaults.
NATIVE = dict(adapter="moq-native-direct", transport="quic", topology="direct", versions=dict(moq=transport.MOQ_REV))


def report():
    return dict(
        epoch=EPOCH, schema_version=SCHEMA_VERSION, dnsmos_model_sha256=DNSMOS_MODEL[1],
        startup=dict(warmup_s=POLICY["warmup_s"], time_to_first_frame_ms=50, time_to_720p_ms=24253,
                     time_to_first_audio_ms=60),
        video=dict(resolution_histogram={"1280x720": 300}, frames_received_pct=98, freeze_pct=2,
                   max_freeze_ms=200, cadence_jitter_ms=2, unreadable_frames=0, effective_fps=29, vmaf=dict(mean=99, p05=95),
                   latency_ms=dict(p50=50, p95=70, p99=90)),
        audio=dict(audio_coverage_pct=100, silence_pct=0, underruns=0, visqol_mos=4.7,
                   clicks=2, buzz_ms=0, clipped_samples=4, true_peak_dbtp=0.1, loudness_lufs=-23,
                   dnsmos_sig=3.7, dnsmos_bak=4.1, dnsmos_ovr=3.4,
                   latency_ms=dict(p50=60, p95=80, p99=95)),
        av_sync=dict(lip_sync_ms=dict(p05=-50, p50=-30, p95=10, p99=20, abs_p95=50), within_10ms_pct=50, within_45ms_pct=100),
    )


class Runner(Folder):
    def setUp(self):
        super().setUp()
        self.manifest = dict(adapter=SENDER.adapter, mode="sender", transport="webrtc-udp", topology="p2p",
                             video_codec="h264", audio_codec="opus", encoder="OpenH264", decoder="libavcodec",
                             h264_profile="42e01f", audio_bitrate_bps=32000, opus_mode=None,
                             versions={"chromium": "145.0.0.1"}, encoded_bytes={"up": 201}, ice_pair=PAIR,
                             quality_limitation_reason="none", cpu_limited_pct=0,
                             quality_limitation_durations=dict(bandwidth=0, cpu=0, none=1, other=0))
        queues = dict(qdiscs=[dict(bytes=0, backlog=0, drops=0), dict(options=dict(seed=1), drops=0)])
        self.impaired = dict(backend="linux-netem", profile="low-bw", seed=1, origin_ms=5000, steps=[],
                             pids=dict(impaired=2, peer=3),
                             snapshots=[dict(up=queues, down=queues)], up=dict(bytes=101), down=dict(bytes=9999),
                             scored=self.scored("low-bw"))

    def scored(self, scenario, before=(700, 0), after=(1700, 0), late=(3, 5), offered=(1000, 2400)):
        """Read these root (bytes, backlog) as the scored seconds begin and end, this many ms late."""
        begin = 5000 + 1000 * POLICY["warmup_s"]
        return [{"time_ms": due + ms, **{
                    way: dict(qdiscs=[dict(bytes=read[0], backlog=read[1], drops=0)],
                              filters=[dict(options=dict(actions=[dict(stats=dict(bytes=offered_value, packets=1))]))])
                    for way in ("up", "down")
                }} for due, ms, read, offered_value in zip(
                    (begin, begin + 1000 * POLICY["duration_s"][scenario]), late, (before, after), offered)]

    def wire(self, cell):
        path = self.root / "wire_series.jsonl"
        first, last = (transport.wire_sample(reading, 5000) for reading in self.impaired["scored"])
        begin = 1000 * POLICY["warmup_s"]
        end = begin + 1000 * POLICY["duration_s"][cell.scenario]
        with path.open("w") as file:
            for at in range(0, end + 1, 100):
                sample = last if at == end else first
                print(json.dumps(sample if at in (begin, end) else dict(sample, time_ms=at)), file=file)
        return path

    def verify(self, cell=SENDER, origin=5000):
        return transport.verify(cell, 1, self.manifest, self.impaired, dict(origin_ms=origin))

    def test_wire_series(self):
        queues = dict(qdiscs=[dict(bytes=30, backlog=4, drops=2), dict(bytes=28, backlog=3, drops=5)])
        reading = dict(time_ms=5105, up=queues, down=queues)
        self.assertEqual(transport.wire_sample(reading, 5000)["up"], dict(bytes=30, backlog=4, drops=2))
        path = self.wire(SENDER)
        rows = [json.loads(line) for line in path.read_text().splitlines()]
        for key, value in (("bytes", 0), ("drops", 1), ("backlog", -1), ("bytes", True)):
            with self.subTest(key=key), patch.dict(rows[-3]["down"], {key: value}), self.assertRaises(ValueError):
                path.write_text("".join(json.dumps(row) + "\n" for row in rows))
                transport.verify_wire(SENDER, self.impaired, path)
        for broken, message in ((rows[:-1], "scored sample"), (rows[:-3] + rows[-2:], "excessive gap")):
            with self.assertRaisesRegex(ValueError, message):
                path.write_text("".join(json.dumps(row) + "\n" for row in broken))
                transport.verify_wire(SENDER, self.impaired, path)
        # Startup samples may be late or absent. Scored boundaries remain required.
        path.write_text("".join(json.dumps(row) + "\n" for row in rows[1:]))
        transport.verify_wire(SENDER, self.impaired, path)

    def test_step_options(self):
        from .__main__ import step_options
        cell = Cell(RECEIVER.adapter, "bufferbloat", "cellular-step", "receiver")
        (self.root / "evidence").mkdir()
        steps = [dict(direction=way, applied_ms=at) for way, at in (("up", 45001), ("down", 45002), ("down", 55009))]
        (self.root / "evidence/impairment.report.json").write_text(json.dumps(dict(origin_ms=5000, steps=steps)))
        self.assertEqual(step_options(cell, self.root), ("--drop-ms", "40002", "--recovery-ms", "50009"))
        self.assertEqual(step_options(SENDER, self.root), ())

    def test_directional_byte_floor(self):
        for cell, other in ((SENDER, "down"), (RECEIVER, "up")):
            self.manifest.update(mode=cell.mode, encoded_bytes={cell.direction: 201})
            self.impaired[other]["bytes"] = 9999
            self.impaired[cell.direction]["bytes"] = 101
            self.verify(cell)
            self.impaired[cell.direction]["bytes"] = 100
            with self.assertRaisesRegex(ValueError, "bypassed"):
                self.verify(cell)

    def test_cpu_limitation_gate(self):
        for cpu in (0, 1, 2, 2.001):
            with self.subTest(cpu=cpu):
                self.manifest.update(cpu_limited_pct=cpu, quality_limitation_durations=dict(
                    bandwidth=25, cpu=cpu, none=70 - cpu, other=5))
                if cpu <= 2:
                    self.verify()
                else:
                    with self.assertRaisesRegex(ValueError, r"exceeds 2%: field=cpu_limited_pct expected='<= 2' actual=2\.001"):
                        self.verify()

        clean = Cell(SENDER.adapter, "bufferbloat", "clean", "sender")
        self.impaired.update(profile=tomllib.loads(clean.profile(1))["name"], scored=self.scored("clean"))
        self.manifest.update(cpu_limited_pct=0, quality_limitation_durations=dict(bandwidth=0, cpu=0, none=0, other=0))
        self.verify(clean)
        self.manifest["quality_limitation_durations"].update(cpu=0.001, none=0.999)
        with self.assertRaisesRegex(ValueError, "CPU limitation on Clean"):
            self.verify(clean)

    def test_cpu_evidence(self):
        for value in (True, None, -1, math.inf, math.nan, "0"):
            with self.subTest(value=value), patch.dict(self.manifest["quality_limitation_durations"], other=value):
                with self.assertRaisesRegex(ValueError, "limitation"):
                    self.verify()
        for value in (False, None, 0.1):
            with self.subTest(value=value), patch.dict(self.manifest, cpu_limited_pct=value):
                with self.assertRaisesRegex(ValueError, r"field=cpu_limited_pct expected=0\.0 actual="):
                    self.verify()
        del self.manifest["quality_limitation_durations"]["cpu"]
        with self.assertRaisesRegex(ValueError, "limitation"):
            self.verify()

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

    def test_diagnostic_accepts_active_local_moq_revision_only(self):
        cell = Cell("moq-native-direct", "livetok-parity", "low-bw", "sender")
        self.manifest.update(adapter=cell.adapter, transport="quic", topology="direct", versions={"moq": "unpinned"},
                             hop={"local": "10.231.0.1:1", "remote": "10.231.0.2:2"})
        with patch.dict(os.environ, {"BENCH_MOQ_REVISION": "unpinned"}):
            with self.assertRaisesRegex(ValueError, "moq|pin"):
                transport.verify(cell, 1, self.manifest, self.impaired, {"origin_ms": 5000})
            transport.verify(cell, 1, self.manifest, self.impaired, {"origin_ms": 5000}, diagnostic=True)

    def test_diagnostic_rejects_unpinned_non_moq_component(self):
        self.manifest["versions"] = {"chromium": "unpinned"}
        with patch.dict(os.environ, {"BENCH_MOQ_REVISION": "unpinned"}), self.assertRaisesRegex(ValueError, "chromium|pin"):
            transport.verify(SENDER, 1, self.manifest, self.impaired, {"origin_ms": 5000}, diagnostic=True)

    def test_quick_plan_and_paired_summary(self):
        self.assertEqual(select_plan("av", baseline=True).av, ("moq-native-direct", "webrtc-chrome-p2p"))
        self.assertEqual(select_plan("voice", baseline=True).voice, ("moq-js-direct", "webrtc-chrome-tuned"))
        av = self.root / "quick/av/moq-native-direct/bufferbloat/cellular-step/sender/1/report.json"
        av.parent.mkdir(parents=True)
        av.write_text(json.dumps({"video": {"vmaf": {"mean": 90}, "frames_received_pct": 99,
                                               "freeze_pct": 1, "latency_ms": {"p95": 120},
                                               "recovery": {"time_to_latency_ms": 400}}}))
        voice = self.root / "quick/voice/moq-js-direct/blackout-1500-mid/sender/1/report.json"
        voice.parent.mkdir(parents=True)
        voice.write_text(json.dumps({"suite": "voice", "uplink": {"wer": 0.1, "speech_coverage_pct": 98,
                                                                      "end_of_turn_ms": 200, "trailing_lost_ms": 0,
                                                                      "rebind_words_lost": 0},
                                     "downlink": {"speech_coverage_pct": 99, "ttfa_ms": 300}}))
        summary = render_summary(self.root / "quick")
        self.assertIn("vmaf", summary)
        self.assertIn("reply coverage", summary)
        previous = self.root / "previous"
        previous.mkdir()
        prior = previous / "av/moq-native-direct/bufferbloat/cellular-step/sender/1/report.json"
        prior.parent.mkdir(parents=True, exist_ok=True)
        prior.write_text(json.dumps({"video": {"vmaf": {"mean": 89}, "frames_received_pct": 99,
                                                  "freeze_pct": 1, "latency_ms": {"p95": 120},
                                                  "recovery": {"time_to_latency_ms": 400}}}))
        self.assertIn("vmaf=89->90 (delta 1)", render_summary(self.root / "quick", previous))
        failed = self.root / "quick/av.failed/graded/report.json"
        failed.parent.mkdir(parents=True)
        failed.write_text(json.dumps({"video": {"vmaf": {"mean": 1}}}))
        self.assertNotIn("invalid A/V quick report path", render_summary(self.root / "quick"))

    def test_quick_summary_filters_selected_plan(self):
        extra = self.root / "quick/voice/moq-js-direct/blackout-1500-mid/sender/1/report.json"
        extra.parent.mkdir(parents=True, exist_ok=True)
        extra.write_text(json.dumps({"suite": "voice", "uplink": {}, "downlink": {}}))
        summary = render_summary(self.root / "quick", plan=select_plan("av"))
        self.assertNotIn("reply coverage", summary)
        self.assertNotIn("moq-js-direct", summary)

    def test_diagnostic_receipt_binds_moq_source_identity(self):
        with patch.dict(os.environ, {"BENCH_MOQ_SRC": "/nix/store/moq-a", "BENCH_MOQ_REVISION": "unpinned"}):
            first = bundle.Diagnostic(self.root / "first", False, None, None, bundle.diagnostic_source_identity())
        with patch.dict(os.environ, {"BENCH_MOQ_SRC": "/nix/store/moq-b", "BENCH_MOQ_REVISION": "unpinned"}):
            second = bundle.Diagnostic(self.root / "second", False, None, None, bundle.diagnostic_source_identity())
        self.assertNotEqual(first.receipt({"evidence": "hash"}), second.receipt({"evidence": "hash"}))

    def test_cpu_only_video(self):
        for key in ("encoder", "decoder"):
            for backend in ("VAAPI", "VA-API", "NVDEC", "nvenc", "V4L2", "VideoToolbox", "MediaCodec", "D3D11", "CUDA"):
                with self.subTest(key=key, backend=backend), patch.dict(self.manifest, {key: f"h264_{backend}"}):
                    with self.assertRaisesRegex(ValueError, f"hardware {key}"):
                        self.verify()

    def test_codec_settings(self):
        for mode in ("audio", "voip", None):
            with patch.dict(self.manifest, opus_mode=mode):
                self.verify()
        for key, invalid in (("h264_profile", (None, 42, "avc1.42e01f", "xxxxxx", "")),
                             ("audio_bitrate_bps", (True, 0, -1, "32000", 1.5, None)),
                             ("opus_mode", ("voice", False, 1, []))):
            for value in invalid:
                with self.subTest(key=key, value=value), patch.dict(self.manifest, {key: value}):
                    with self.assertRaisesRegex(ValueError, key):
                        self.verify()
            with patch.dict(self.manifest), self.assertRaisesRegex(ValueError, key):
                del self.manifest[key]
                self.verify()

    def test_bad_impairment(self):
        self.verify()
        for pids in (None, dict(peer=2), dict(peer=2, impaired=2), dict(peer=True, impaired=2)):
            with self.subTest(pids=pids), patch.dict(self.impaired, pids=pids), self.assertRaisesRegex(ValueError, "field=pids"):
                self.verify()
        unseeded = dict(qdiscs=[{}, dict(options=dict(seed=2))])
        for key, value in (("backend", "moq-shaper"), ("profile", "3g"), ("seed", 2), ("seed", True),
                           ("up", {}), ("down", dict(bytes=0)), ("steps", [dict(direction="up", at_ms=0, bits_per_second=1)]),
                           ("snapshots", [dict(up=unseeded, down=unseeded)])):
            with self.subTest(key=key), patch.dict(self.impaired, {key: value}), self.assertRaises(ValueError):
                self.verify()
        with self.assertRaisesRegex(ValueError, "disagree on origin_ms"):
            self.verify(origin=5001)

    def test_diagnostics_select_only_matching_jobs_and_baselines(self):
        from . import __main__ as runner

        cells = runner.select("webrtc-livekit-sfu", "livetok-parity", None, "receiver")
        self.assertEqual([(cell.scenario, cell.mode) for cell in cells],
                         [("clean", "sender"), *((name, "receiver") for name in GROUPS["livetok-parity"])])
        cells = runner.select("moq-js-direct", "livetok-parity", "3g", "receiver")
        self.assertEqual([(cell.scenario, cell.mode) for cell in cells], [("clean", "receiver"), ("3g", "receiver")])
        self.assertFalse(runner.select(None, "workloads", "3g", None))
        self.assertNotIn("workloads", GROUPS)
        self.assertFalse(runner.select(SENDER.adapter, None, None, "receiver"))
        self.assertEqual(bundle.selected_seeds([2, 3, 2], SEEDS), (2, 3))
        for invalid in ([], [0], [1, 4]):
            with self.assertRaises(ValueError):
                bundle.selected_seeds(invalid, SEEDS)

    def test_resume_preserves_unrelated_files_when_replacing_a_seed(self):
        diagnostic = bundle.Diagnostic(self.root / "out", False, None, None)
        seed = diagnostic.output / SENDER.path / "1"
        seed.mkdir(parents=True)
        graded = self.root / "graded"
        graded.mkdir()
        (graded / "comparison.mp4").write_bytes(b"new capture")
        hashes = bundle.fingerprint(graded, ("comparison.mp4",))
        with self.assertRaisesRegex(ValueError, "unrecognized diagnostic directory"):
            diagnostic.save(graded, SENDER, 1, hashes)
        (seed / ".verified.json").write_text("{}")
        for name in ("notes.txt", "comparison.mp4/notes.txt"):
            with self.subTest(name=name):
                note = seed / name
                note.parent.mkdir(exist_ok=True)
                note.write_text("keep me")
                with self.assertRaisesRegex(ValueError, "unexpected diagnostic entry"):
                    diagnostic.save(graded, SENDER, 1, hashes)
                self.assertEqual(note.read_text(), "keep me")
                self.assertEqual((seed / ".verified.json").read_text(), "{}")
                note.unlink()

    def test_diagnostic_flags_never_publish(self):
        from . import __main__ as runner

        def stamp(command, check):
            self.assertEqual(command[2], "--durations")
            for seconds in command[3:]:
                (command[1] / seconds).mkdir(parents=True)

        def measure(stage, jobs, *args, diagnostic, **kwargs):
            measured.extend(jobs)
            self.assertEqual(diagnostic.output, output)
            self.assertEqual(diagnostic.keep_failed, "--keep-failed" in flags)

        def video(path):
            seconds = int(path.parent.name)
            return range(seconds * runner.FPS)

        for flags in (["--suite", "bufferbloat"], ["--preset", "game-stream", "--adapter", "webrtc-chrome-p2p", "--scenario", "av-bloat"],
                      ["--mode", "receiver"], ["--seed", "2", "--seed", "3"],
                      ["--keep-failed"], ["--resume"]):
            output, measured = self.root / flags[0], []
            with (self.subTest(flags=flags), patch.object(sys, "argv", ["runner", str(output), *flags]),
                  patch.object(runner.perceptual, "prefetch"), patch.object(runner, "exclusive"),
                  patch.object(runner, "check_support"),
                  patch.object(runner, "build"), patch.object(runner, "Video", video),
                  patch.object(runner.subprocess, "run", stamp), patch.object(runner, "measure", measure),
                  patch.object(runner, "index", side_effect=AssertionError("diagnostic publication"))):
                runner.main()
                self.assertTrue(measured)
                self.assertEqual({seed for _, seed in measured}, {2, 3} if "--seed" in flags else set(SEEDS))
                if "--preset" in flags:
                    self.assertEqual({cell.latency_budget for cell, _ in measured if cell.scenario != "clean"}, {(200, 1000)})
                self.assertFalse((output / "index.json").exists())

    def test_contract_error_names_requested_cell_and_observation(self):
        self.manifest["video_codec"] = "vp8"
        with self.assertRaises(ValueError) as error:
            self.verify()
        for item in (f"cell={SENDER.path}", "seed=1", "field=video_codec", "expected='h264'", "actual='vp8'"):
            self.assertIn(item, str(error.exception))

    def test_step_schedule(self):
        cell = Cell(SENDER.adapter, "bufferbloat", "cellular-step", "sender")
        steps = [dict(direction="up", at_ms=at, bits_per_second=rate, scheduled_ms=35000 + at, applied_ms=35001 + at)
                 for at, rate in ((10000, 500_000), (20000, 2_000_000))]
        self.impaired.update(profile="cellular-step", steps=steps, scored=self.scored("cellular-step"))
        self.verify(cell)
        for bad in (steps[:1], steps[::-1], [steps[0], {**steps[1], "bits_per_second": 1}],
                    [steps[0], {**steps[1], "applied_ms": 54999}], [steps[0], {**steps[1], "applied_ms": 56000}]):
            with self.subTest(steps=bad), patch.dict(self.impaired, steps=bad), self.assertRaisesRegex(ValueError, "step"):
                self.verify(cell)

        with patch.dict(self.impaired, steps=[steps[0], {**steps[1], "applied_ms": 54999}]):
            with self.assertRaisesRegex(ValueError, "due_ms=55000 actual_ms=54999 delta_ms=-1 limit_ms=100"):
                self.verify(cell)

    def test_scored_bytes(self):
        """A queue counts for the seconds that filled it, whenever it drains."""
        for before, after, want in (((700, 0), (1700, 0), 1000), ((700, 300), (1700, 0), 700), ((700, 0), (1700, 300), 1300),
                                    ((700, 300), (1700, 300), 1000)):
            with self.subTest(before=before, after=after):
                verdict = self.verify_scored(before=before, after=after)
                self.assertEqual((verdict["scored_bytes"], verdict["scored_ms"]), (want, 10_002))
                self.assertEqual(verdict["offered_bytes"], 1400)
        for offered in ((1000, 999), (-1, 2000), (True, 2000)):
            with self.subTest(offered=offered), self.assertRaisesRegex(ValueError, "offered bytes"):
                self.verify_scored(offered=offered)
        delivered = 3 * netns.FRAME
        for shortfall in (1, netns.FRAME, netns.FRAME + 1, 2 * netns.FRAME):
            offered = delivered - shortfall
            args = dict(before=(700, 0), after=(700 + delivered, 0), offered=(1000, 1000 + offered))
            with self.subTest(shortfall=shortfall):
                if shortfall <= netns.FRAME:
                    verdict = self.verify_scored(**args)
                    self.assertEqual((verdict["offered_bytes"], verdict["scored_bytes"]), (offered, delivered))
                else:
                    with self.assertRaisesRegex(ValueError, "more than one wire frame"):
                        self.verify_scored(**args)
        # A late reading voids the capture, like a late step, and so does a link nothing entered.
        for reason, bend in (("off schedule", dict(late=(1000, 5))), ("off schedule", dict(late=(3, 1000))),
                             ("off schedule", dict(late=(-1, 5))), ("no up traffic", dict(before=(700, 1000)))):
            with self.subTest(bend=bend), self.assertRaisesRegex(ValueError, reason):
                self.verify_scored(**bend)

    def verify_scored(self, **read):
        with patch.dict(self.impaired, scored=self.scored("low-bw", **read)):
            return self.verify()

    def test_merge(self):
        near = dict(mode="sender", encoder="x264", versions=dict(chromium="1.2.3"), ice_pair=PAIR)
        far = dict(mode="sender", decoder="lavc", versions=dict(other="1.2.4"),
                   ice_pair=dict(local=PAIR["remote"], remote=PAIR["local"]))
        merged = transport.merge(SENDER, near, far)
        self.assertEqual((merged["ice_pair"], merged["encoder"], merged["decoder"]), (PAIR, "x264", "lavc"))
        self.assertEqual(merged["versions"], dict(chromium="1.2.3", other="1.2.4"))
        self.assertEqual(merged["peer"], far)
        with self.assertRaisesRegex(ValueError, "roles selected different ICE pairs") as wrong_pair:
            transport.merge(SENDER, near, {**far, "ice_pair": PAIR})
        self.assertIn(f"expected={far['ice_pair']} actual={PAIR}", str(wrong_pair.exception))
        for key, value in (("mode", "receiver"), ("versions", dict(chromium="9.9.9")), ("ice_pair", None)):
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
        # Subjective lip sync offset and cadence do not fail the objective Clean integrity gate.
        relaxed = report()
        relaxed["video"]["effective_fps"] = 28.5
        relaxed["av_sync"].update(lip_sync_ms={"p05": 20, "p50": 60, "p95": 95, "p99": 99, "abs_p95": 95}, within_45ms_pct=50)
        bundle.clean(relaxed, bundle.metrics(relaxed))
        for section, key, value in (
            ("startup", "time_to_first_frame_ms", None), ("startup", "time_to_first_audio_ms", None),
            ("startup", "time_to_720p_ms", None), ("startup", "time_to_720p_ms", 30000.1),
            ("startup", "warmup_s", 0), ("video", "resolution_histogram", {}),
            ("video", "resolution_histogram", {"640x360": 1, "1280x720": 299}),
            ("video", "frames_received_pct", 97.99), ("video", "vmaf", None),
            ("video", "vmaf", {"mean": 69.99, "p05": 0}), ("audio", "visqol_mos", 2.79),
            ("audio", "audio_coverage_pct", 97.99), ("audio", "silence_pct", 2.01),
            ("av_sync", "lip_sync_ms", None),
        ):
            with self.subTest(key=key), patch.dict(good[section], {key: value}), self.assertRaises(ValueError):
                bundle.clean(good, bundle.metrics(good))

    def test_latency_budget_contract(self):
        game = Cell("webrtc-chrome-p2p", "bufferbloat", "av-bloat", "sender", 200, 1000)
        self.assertEqual(game.latency_budget, (200, 1000))
        steps = [dict(direction="up", at_ms=at, bits_per_second=rate, scheduled_ms=35000 + at, applied_ms=35001 + at)
                 for at, rate in ((10000, 450_000), (25000, 4_000_000))]
        self.impaired.update(profile="av-bloat", steps=steps, scored=self.scored("av-bloat"))
        with self.assertRaisesRegex(ValueError, "missing latency_budget"):
            self.verify(game)
        # Chrome P2P supports a minimum floor (jitterBufferTarget) only and reports applied_max_ms as null.
        self.manifest["latency_budget"] = dict(requested_min_ms=200, requested_max_ms=1000,
                                               applied_min_ms=200, applied_max_ms=None)
        self.verify(game)
        # Claiming a max skip cap on a floor-only stack must be rejected.
        for bad in (
            dict(requested_min_ms=200, requested_max_ms=1000, applied_min_ms=200, applied_max_ms=1000),
            dict(requested_min_ms=0, requested_max_ms=1000, applied_min_ms=0, applied_max_ms=None),
            dict(requested_min_ms=200, requested_max_ms=1000, applied_min_ms=-1, applied_max_ms=None),
        ):
            with self.subTest(bad=bad), patch.dict(self.manifest, latency_budget=bad), self.assertRaises(ValueError):
                self.verify(game)
        # A stack with no configurable playout-latency bound must report null for both.
        with patch.dict(ROWS, {game.adapter: replace(ROWS[game.adapter], can_floor_min=False)}):
            for field, val in (("applied_min_ms", 200), ("applied_max_ms", 1000)):
                bare = {**self.manifest["latency_budget"], "applied_min_ms": None, "applied_max_ms": None}
                with self.subTest(field=field), patch.dict(self.manifest, latency_budget=bare):
                    self.verify(game)
                    bare[field] = val
                    with self.assertRaisesRegex(ValueError, f"cannot enforce {field}"):
                        self.verify(game)
        # MoQ supports both bounds, but min cannot exceed max.
        native = Cell(NATIVE["adapter"], "bufferbloat", "av-bloat", "sender", 200, 1000)
        self.assertFalse(ROWS[native.adapter].supports_budget(200, 1000))
        self.assertTrue(ROWS[native.adapter].supports_budget(1000, 1000))
        self.manifest.update(NATIVE, hop=self.manifest.pop("ice_pair"))
        self.manifest["latency_budget"]["applied_max_ms"] = 1000
        self.verify(native)
        self.manifest["latency_budget"]["applied_min_ms"] = 1200
        with self.assertRaisesRegex(ValueError, "exceeds"):
            self.verify(native)
        # Diagnostic overrides with an inverted latency range are rejected up front.
        from . import __main__ as runner_main
        with self.assertRaisesRegex(ValueError, "must not exceed"):
            runner_main.run(self.root / "inv", adapter="webrtc-chrome-p2p", scenario="av-bloat", min_latency_ms=1200, max_latency_ms=100)
        with self.assertRaisesRegex(ValueError, "empty matrix"):
            runner_main.run(self.root / "skip", adapter=native.adapter, scenario="does-not-exist")

    def test_lock(self):
        with patch.object(host, "LOCK", self.root / "lock"), host.exclusive():
            with self.assertRaises(BlockingIOError), host.exclusive():
                self.fail("two concurrent runs")

    def watch(self, *seconds, returncode=0, idle_s=15):
        """Monitor a 16-core host whose seconds each bend what one quiet second costs. Return the log."""
        rows = [dict(time_ns=0, cpu_s=0, idle_s=0, iowait_s=0, steal_s=0, capture_cpu_s=0)]
        for bend in seconds:
            # The capture uses one core. Whatever takes time also shows up as busy.
            spent = dict(time_ns=10**9, idle_s=idle_s, iowait_s=0, steal_s=0, capture_cpu_s=16 - idle_s, outside_s=0) | bend
            spent["cpu_s"] = sum(spent[key] for key in ("iowait_s", "steal_s", "capture_cpu_s", "outside_s"))
            rows.append({key: value + spent[key] for key, value in rows[-1].items()})
        capture = Mock(returncode=None, pid=os.getpid(), args=["adapter"])
        polls = iter([None] * (len(rows) - 1) + [returncode])
        capture.poll.side_effect = lambda: setattr(capture, "returncode", next(polls))
        capture.wait.side_effect = subprocess.TimeoutExpired("adapter", 1)
        log = Path(tempfile.mkdtemp(dir=self.root)) / "host.jsonl"
        try:
            host.monitor(capture, log, 5, Mock(side_effect=rows))
        finally:
            self.logged = [json.loads(line) for line in log.read_text().splitlines()]
        self.assertEqual(self.logged, rows)

    def test_one_second_of_contention_voids(self):
        steal, outside = host.STEAL_LIMIT_MS / 1000, host.OUTSIDE_LIMIT_MS / 1000
        # The limits themselves still pass, on every second, and so does waiting for a disk.
        self.watch(*[dict(steal_s=steal, outside_s=outside, iowait_s=2)] * 5)
        for reason, spike in (("hypervisor took 30 ms", dict(steal_s=steal + 0.01)),
                              ("other work used 300 ms", dict(outside_s=0.3)),
                              ("other work used 110 ms", dict(outside_s=outside + 0.01, capture_cpu_s=12))):
            # Also in the short interval in which the capture ends.
            for when in (dict(), dict(time_ns=10**7, idle_s=0, capture_cpu_s=0)):
                with self.subTest(reason=reason, when=when), self.assertRaisesRegex(host.ContendedHost, reason):
                    self.watch({}, spike | when)
                self.assertEqual(len(self.logged), 3)

    def test_sustained_saturation_voids(self):
        # The capture fills the host by itself.
        full = dict(idle_s=0.7, capture_cpu_s=15.3)
        self.watch(full, {}, full, {})
        with self.assertRaisesRegex(host.ContendedHost, "sustained CPU saturation"):
            self.watch({}, full, full)

    def test_monitor_failures(self):
        for step in (0, -1):
            with self.subTest(step=step), self.assertRaisesRegex(ValueError, "clock regressed"):
                self.watch({}, dict(time_ns=step))
        # The adapter's own failure wins over contention, which a run may retry.
        for bend in ({}, dict(steal_s=1)):
            with self.subTest(bend=bend), self.assertRaises(subprocess.CalledProcessError) as raised:
                self.watch({}, bend, returncode=3)
            self.assertEqual(raised.exception.returncode, 3)

    def test_real_runs_allow_a_tenth_of_a_second_per_step(self):
        self.verify_scored(late=(99, 5))
        with self.assertRaisesRegex(ValueError, "delta_ms=100 limit_ms=100"):
            self.verify_scored(late=(100, 5))

    def test_wait_for_quiet_requires_three_policy_samples(self):
        reads = Mock(side_effect=[96, 97, 4, 96, 97, 4, 4, 4])
        host.wait_for_quiet(5, reads)
        self.assertEqual(reads.call_count, 8)

    def test_lock_creation_is_permission_safe_and_existing_open_has_no_create(self):
        lock = self.root / "lock"
        previous_umask = os.umask(0o077)
        self.addCleanup(os.umask, previous_umask)
        with patch.object(host, "LOCK", lock):
            with host.exclusive():
                self.assertEqual(lock.stat().st_mode & 0o777, 0o644)
            with patch.object(host.os, "open", wraps=host.os.open) as opened, host.exclusive():
                flags = [call.args[1] for call in opened.call_args_list]
                self.assertTrue(flags)
                self.assertFalse(flags[0] & host.os.O_CREAT)

    def test_lock_creation_race_reopens_existing_file(self):
        lock = self.root / "lock"
        real_open = host.os.open
        calls = []

        def raced(path, flags, mode=0o777):
            calls.append(flags)
            if len(calls) == 1:
                raise FileNotFoundError
            if len(calls) == 2:
                real_open(path, flags, mode)
                raise FileExistsError
            return real_open(path, flags, mode)

        with patch.object(host, "LOCK", lock), patch.object(host.os, "open", side_effect=raced), host.exclusive():
            self.assertEqual(len(calls), 3)
            self.assertFalse(calls[0] & host.os.O_CREAT)
            self.assertTrue(calls[1] & host.os.O_EXCL)
            self.assertFalse(calls[2] & host.os.O_CREAT)

    def test_doctor_subcommand_is_reachable(self):
        from . import doctor
        from . import __main__ as runner

        with patch.object(os.sys, "argv", ["runner", "doctor"]), patch.object(doctor, "main", return_value=0) as called:
            self.assertEqual(runner.main(), 0)
            called.assert_called_once_with()

    def test_default_cache_uses_environment(self):
        from grader.stamp import default_cache

        with patch.dict(os.environ, {"BENCH_CACHE_DIR": "~/bench-cache"}, clear=False):
            self.assertEqual(default_cache(), Path.home() / "bench-cache")

    def test_doctor_reports_supported_host(self):
        from . import doctor

        usage = type("Usage", (), {"free": doctor.DOCTOR_DISK_BYTES + 1})()
        memory = type("Memory", (), {"available": doctor.MEMORY_BYTES})()
        tc = type("Result", (), {"returncode": 0, "stderr": ""})()
        with (patch.object(doctor.platform, "system", return_value="Linux"),
              patch.object(doctor.platform, "platform", return_value="Linux test"),
              patch.object(doctor.platform, "release", return_value="6.13.0"),
              patch.object(doctor, "_tc_version", return_value=(6, 7)),
              patch.object(doctor.subprocess, "run", return_value=tc),
              patch.object(doctor.Path, "is_file", return_value=True),
              patch.object(doctor.shutil, "disk_usage", return_value=usage),
              patch.object(doctor, "_tmpfs", return_value=None),
              patch("psutil.virtual_memory", return_value=memory)):
            self.assertTrue(doctor.check(self.root))

    def test_matrix(self):
        cells = list(matrix())
        self.assertEqual(len(cells), 92)
        for scenario in SCENARIOS.values():
            self.assertFalse({"label", "about"} & scenario.keys())
        expected = {
            Cell(adapter, group, scenario, mode)
            for group, names in GROUPS.items() for scenario in names
            for adapter, row in ROWS.items() if row.supports_budget(*scenario_budget(scenario))
            for mode in row.modes(scenario)
        }
        self.assertCountEqual(cells, expected)
        self.assertNotIn("workloads", GROUPS)
        both = {cell.adapter for cell in cells if cell.scenario != "clean" and cell.mode == "receiver"}
        self.assertEqual(both, {"moq-js-direct", "moq-js-relay", "moq-native-relay", "webrtc-livekit-sfu", "webrtc-mediasoup-sfu"})
        self.assertEqual(len(set(SEEDS)), 3)
        clean = {cell for cell in expected if cell.scenario == "clean"}
        self.assertEqual({cell.adapter for cell in clean}, ROWS.keys())
        self.assertEqual(set(cells[:len(clean)]), clean)
        self.assertEqual(tomllib.loads(cells[0].profile(SEEDS[0]))["name"], "near-zero")
        with self.assertRaisesRegex(ValueError, "incomplete"):
            bundle.index(self.root, {(SENDER, 1): report()})
        invalid = {"epoch": EPOCH + 1, "schema_version": 9}
        for field in ("epoch", "schema_version"):
            with self.assertRaisesRegex(ValueError, "incompatible"):
                bundle.metrics({**report(), field: invalid[field]})
        with self.assertRaisesRegex(ValueError, "incompatible schema_version"):
            bundle.metrics({**report(), "schema_version": SCHEMA_VERSION - 1})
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
        ready = receipts(self.root, [SENDER], SEEDS, bundle.EVIDENCE, json.dumps(report()), bundle.fingerprint)
        path = self.root / SENDER.path / str(SEEDS[-1])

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

    def test_index_carries_contention_rerun_provenance(self):
        ready = receipts(self.root, [SENDER], SEEDS, bundle.EVIDENCE, json.dumps(report()), bundle.fingerprint)
        rerun = dict(cell=str(SENDER.path), seed=1, attempt=1, reason="contended host", timestamp_utc="2026-12-27T18:00:00Z")
        with patch.object(bundle, "matrix", return_value=[SENDER]):
            self.assertEqual(bundle.index(self.root, ready, [rerun])["contention_reruns"], [rerun])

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
        expected = {(adapter, mode) for adapter, row in ROWS.items()
                    for names in GROUPS.values() for name in names for mode in row.modes(name)}
        self.assertEqual({(cell.adapter, cell.mode) for cell in cells}, expected)
        for cell in cells:
            with self.subTest(adapter=cell.adapter, mode=cell.mode):
                native = cell.adapter.startswith("moq-native") or (cell.adapter, cell.mode) == ("moq-js-direct", "sender")
                if native:
                    evidence, (video, audio) = self.present(cell)
                    np.testing.assert_allclose(video, [200 / 6, 400 / 6], atol=1e-6)
                    self.assertEqual(audio, [37])
                    self.assertEqual(evidence["applied"]["audio_output_ms"], 30)
                    # A row that already delayed its media would be delayed twice.
                    with self.assertRaisesRegex(ValueError, "hand-off"):
                        self.present(cell, observed=BROWSER)
                else:
                    observed = CANVAS if cell.adapter.startswith("moq-js-") else BROWSER
                    evidence, shown = self.present(cell, observed=observed)
                    self.assertEqual(shown, [[5, 40], [7]])
                    self.assertEqual(evidence["observed"], observed)
                    with self.assertRaisesRegex(ValueError, "missing the browser's"):
                        self.present(cell)
                self.assertEqual((evidence["plane"], evidence["source"]), ("user", "runner" if native else "browser"))

    def test_canvas_requires_scanout_and_an_uninterrupted_speaker(self):
        for adapter in ("moq-js-relay", "moq-js-direct"):
            cell = Cell(adapter, "bufferbloat", "clean", "receiver")
            self.present(cell, observed=dict(CANVAS, decoded_frames=0, scanout_ms=0, playing_refresh_ms=None), video=())
            for bad in (dict(scanout_ms=0), dict(display_feedback_ms=16.6, scanout_ms=0), dict(playing_refresh_ms=33),
                        dict(speaker_withdrawn_ms=0.01), dict(speaker_withdrawn_ms=False), dict(speaker_withdrawn_ms=None)):
                with self.subTest(adapter=adapter, bad=bad), self.assertRaises(ValueError):
                    self.present(cell, observed=CANVAS | bad)
            with self.assertRaisesRegex(ValueError, "speaker clock"):
                self.present(cell, observed=BROWSER)

    def test_reference_display(self):
        cell = Cell(NATIVE["adapter"], SENDER.group, SENDER.scenario, SENDER.mode)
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


@unittest.skipUnless(sys.platform == "linux", "requires Linux process times")
class HostTimes(Folder):
    """Read real processes. Other work on this host may only add to what ran outside."""

    # Burn CPU in a child, reap it, then stay until told to go.
    BURN = """
import subprocess, sys
spin = "import time\\nwhile time.process_time() < 0.4: pass"
subprocess.run([sys.executable, "-c", spin], check=True)
print("done", flush=True)
sys.stdin.read()
"""

    def burn(self):
        process = subprocess.Popen([sys.executable, "-c", self.BURN], stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        self.addCleanup(process.__exit__, None, None, None)
        self.addCleanup(process.kill)
        return process

    def test_reaped_children_still_count_for_the_capture(self):
        capture = self.burn()
        before = host.sample(capture)
        self.assertEqual(capture.stdout.readline(), b"done\n")
        after = host.sample(capture)
        self.assertEqual([p["pid"] for p in after["processes"]], [os.getpid(), capture.pid])
        self.assertGreaterEqual(after["capture_cpu_s"] - before["capture_cpu_s"], 0.38)
        # The capture itself has now been reaped too.
        capture.communicate()
        final = host.sample(capture)
        self.assertEqual([p["pid"] for p in final["processes"]], [os.getpid()])
        self.assertGreaterEqual(final["capture_cpu_s"], after["capture_cpu_s"])

    def test_exit_while_listed(self):
        """A process that exits between the listing and its reading moves to its parent's account."""
        script = "import subprocess, sys; subprocess.run([sys.executable, '-c', sys.argv[1]]); print('done', flush=True); sys.stdin.read()"
        spin = "import sys, time\nwhile time.process_time() < 0.4: pass\nprint('spun', flush=True); sys.stdin.readline()"
        capture = subprocess.Popen([sys.executable, "-c", script, spin], stdin=subprocess.PIPE, stdout=subprocess.PIPE, bufsize=0)
        self.addCleanup(capture.__exit__, None, None, None)
        self.addCleanup(capture.kill)
        before = host.sample(capture)["capture_cpu_s"]
        self.assertEqual(capture.stdout.readline(), b"spun\n")
        child = next(p["pid"] for p in host.sample(capture)["processes"] if p["ppid"] == capture.pid)
        original, exited = host.capture_pid, []

        def exits(pid):
            if pid == capture.pid and not exited:
                found = original(pid)
                capture.stdin.write(b"\n")
                self.assertEqual(capture.stdout.readline(), b"done\n")
                exited.append(child)
                return found
            return original(pid)
        with patch.object(host, "capture_pid", exits):
            after = host.sample(capture)
        self.assertEqual(exited, [child])
        self.assertNotIn(child, [p["pid"] for p in after["processes"]])
        self.assertGreaterEqual(after["capture_cpu_s"] - before, 0.38)

    def test_other_work_voids_the_capture(self):
        capture = subprocess.Popen(["sleep", "20"])
        self.addCleanup(capture.__exit__, None, None, None)
        self.addCleanup(capture.kill)
        self.burn()
        log = self.root / "host.jsonl"
        with self.assertRaisesRegex(host.ContendedHost, "other work used"):
            host.monitor(capture, log, 0)
        rows = [json.loads(line) for line in log.read_text().splitlines()]
        self.assertGreater(host.lost_ms(*rows[-2:])[1], host.OUTSIDE_LIMIT_MS)
        for row in rows:
            self.assertEqual([p["pid"] for p in row["processes"]], [os.getpid(), capture.pid])


class Phases(unittest.TestCase):
    """Advance a capture clock independently of the host scheduler."""

    def simulate(self, peer_exit, local_exit, *, budget=None):
        clock = 0
        peer, local = Mock(returncode=None, pid=2), Mock(returncode=None, pid=3)
        for child in (peer, local):
            child.poll.return_value = None

        def advance(seconds):
            nonlocal clock
            clock += round(seconds * 1000)
            if clock >= peer_exit:
                peer.returncode = 0
            if clock >= local_exit:
                local.returncode = 0

        self.attempts = []

        def apply(phase, due):
            self.attempts.append((phase, due, clock))
            return len(self.attempts) > 1  # First edge waits for live traffic.

        with (patch.object(netns, "check_support"), patch.object(netns, "setup"),
              patch.object(netns, "process", side_effect=[nullcontext(peer), nullcontext(local)]),
              patch.object(netns, "now", lambda: clock), patch.object(netns.time, "sleep", advance)):
            capture = netns.PhaseSupervisor(transport.LINKS)
            with capture.peer(["peer"]) as remote:
                return capture.run(remote, ["local"], caller_budget_ms=budget,
                                   read_anchor=lambda start: start + 15 if clock >= 20 else None,
                                   phases=2, scheduled=lambda phase, start: start + 10,
                                   apply=apply)

    def test_due_phases_keep_their_order(self):
        self.assertEqual(self.simulate(50, 60), (15, 2, 3))
        self.assertEqual(self.attempts, [(0, 25, 30), (0, 25, 40), (1, 25, 40)])

    def test_caller_must_survive_the_step(self):
        self.assertEqual(self.simulate(60, 30, budget=100), (15, 0, 3))
        self.assertEqual(self.attempts, [])

    def test_drain_and_capture_deadlines(self):
        for exits in ((10, math.inf), (math.inf, 10)):
            with self.assertRaisesRegex(TimeoutError, "outlived"):
                self.simulate(*exits)
        with self.assertRaisesRegex(TimeoutError, "did not drain"):
            self.simulate(math.inf, 60, budget=2 * netns.BIND_MS)
        with self.assertRaisesRegex(TimeoutError, "profile deadline"):
            self.simulate(10, math.inf, budget=2 * netns.BIND_MS)


class Commands(unittest.TestCase):
    """Both suites' locked profiles must reach `tc` as the exact commands in `fixtures/tc.json`."""

    def sent(self, links, profile, install):
        """Record what installing both directions and every step writes to `tc`."""
        found = []
        with patch.object(netns.Link, "batch", lambda _, *commands: found.extend(" ".join(map(str, command)) for command in commands) or []):
            for direction, link in links.items():
                install(link, profile.get(direction, {}), netns.netem_seed(profile, direction))
        return found

    def test_epoch_commands(self):
        expected = json.loads((FIXTURES / "tc.json").read_text())

        def staged(link, config, seed):
            netns.impair(link, config, seed)
            link.count_egress()
            for step in config.get("steps", ()):
                netns.step(link, config, step["bits_per_second"], seed)

        def flat(link, config, seed):
            netns.impair_packets(link, config, seed)
            for step in config.get("steps", ()):
                netns.impair_packets(link, config, seed, step)

        self.maxDiff = None
        self.assertEqual({str(Path(*cell.path.parts[1:])): self.sent(transport.LINKS, tomllib.loads(cell.profile(3)), staged)
                          for cell in matrix()}, expected["av"])
        self.assertEqual({name: self.sent(network.LINKS, tomllib.loads(VoiceCell(next(iter(VOICE_ROWS)), name).profile_text(3)), flat)
                          for name in voice_profiles()}, expected["voice"])

    def test_bad_packet_queues(self):
        rate = dict(bits_per_second=1_000_000, burst=1500, queue="500ms")
        # A queue too short for the burst still holds it.
        self.assertIn("limit 3 ", " ".join(map(str, netns.packet_queue(dict(delay="1ms", rate={**rate, "burst": 2401, "queue": "1ms"})))))
        for config, bits_per_second in ((dict(rate={**rate, "burst": 0}), None), (dict(rate={**rate, "burst": 1.5}), None),
                                        (dict(rate={**rate, "queue": 500}), None), (dict(rate={**rate, "bits_per_second": -1}), None),
                                        (dict(rate=rate), -1), ({}, 1_000_000), (dict(batch=dict(count=0, window="20ms")), None), (dict(loss=2), None)):
            with self.subTest(config=config, bits_per_second=bits_per_second), self.assertRaises(ValueError):
                netns.packet_queue(dict(delay="1ms", **config), bits_per_second)


class Launch(Folder):
    """Every capture of either suite runs through one launch, which refuses a changed input."""

    def test_relay_log_survives_a_killed_adapter_without_keep_failed(self):
        source, evidence = self.root / "source", self.root / "evidence"
        source.mkdir()
        evidence.mkdir()
        (evidence / "profile.toml").touch()
        command = [sys.executable, "-c", """
import os, signal, sys
from pathlib import Path
Path(sys.argv[1]).write_bytes(b"relay after bind\\n")
os.kill(os.getpid(), signal.SIGKILL)
""", self.root / "relay.log"]
        stderr = io.BytesIO()
        with (patch.object(sys, "stderr", Mock(buffer=stderr)),
              self.assertRaises(subprocess.CalledProcessError) as failure):
            supervisor.launch(command, source, evidence, 0)
        self.assertEqual(failure.exception.returncode, -signal.SIGKILL)
        self.assertEqual(stderr.getvalue(), b"relay after bind\n")
        self.assertFalse((evidence / "stderr.log").exists())

    def launch(self, change):
        source, evidence = self.root / "source", self.root / "evidence"
        for folder in (source / "deep", evidence):
            folder.mkdir(parents=True, exist_ok=True)
        for file in (source / "a.wav", source / "deep/b.wav", evidence / "profile.toml"):
            file.write_text("same")
        with patch.object(supervisor, "monitor"):
            supervisor.launch([sys.executable, "-c", ""], source, evidence, 5)
            self.assertFalse((evidence / "stderr.log").exists())
            with patch.object(supervisor, "monitor", lambda *_: change(source, evidence)):
                supervisor.launch([sys.executable, "-c", ""], source, evidence, 5)

    def test_changed_inputs(self):
        for reason, change in (("reference", lambda source, _: (source / "deep/b.wav").write_text("same")),
                               ("reference", lambda source, _: (source / "new.wav").touch()),
                               ("reference", lambda source, _: (source / "a.wav").unlink()),
                               ("impairment profile", lambda _, evidence: (evidence / "profile.toml").write_text("other"))):
            with self.subTest(reason=reason), self.assertRaisesRegex(ValueError, f"changed .*{reason}"):
                self.launch(change)

    def test_contention_rejects_a_changed_reference(self):
        source, evidence = self.root / "source", self.root / "evidence"
        source.mkdir()
        evidence.mkdir()
        (source / "input.wav").write_text("same")
        (evidence / "profile.toml").write_text("same")

        def contend(*_):
            (source / "new.wav").touch()
            raise host.ContendedHost("contended host")

        with patch.object(supervisor, "monitor", side_effect=contend):
            with self.assertRaisesRegex(ValueError, "changed the stamped reference"):
                supervisor.launch([sys.executable, "-c", ""], source, evidence, 5)

    def test_output_appears_whole_or_not_at_all(self):
        output = self.root / "runs/output"
        with self.assertRaisesRegex(RuntimeError, "failed"), bundle.staged(output) as stage:
            (stage / "bundle").mkdir()
            raise RuntimeError("failed")
        self.assertEqual(list(output.parent.iterdir()), [])
        with bundle.staged(output) as stage:
            (stage / "bundle").mkdir()
            self.assertFalse(output.exists())
        self.assertEqual(list(output.parent.iterdir()), [output])
        with self.assertRaises(FileExistsError), bundle.staged(output):
            self.fail("overwrote a run")


@on_linux
class Netns(unittest.TestCase):
    """Run the fixture roles, or raw datagrams, over the kernel's own queues."""

    def capture(self, cell=SENDER, seed=1, profile=None, scored_s=0.1, **bend):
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
        self.log = work / "evidence/stderr.log"
        with (patch.object(transport, "ROOT", root), patch.dict(os.environ, AV_FIXTURE=json.dumps(bend)),
              # Fixture runs publish no scores, so they do not need an idle host.
              patch.dict(POLICY, warmup_s=0.1, duration_s={cell.scenario: scored_s}, min_idle_pct=0),
              patch.multiple(host, STEAL_LIMIT_MS=math.inf, OUTSIDE_LIMIT_MS=math.inf), patch.object(netns, "STEP_LATE_MS", 1000),
              # The fixture also disables the host monitor, so synthetic supervisor
              # scheduling is not evidence about the production wire bound.
              patch.object(transport, "WIRE_GAP_MS", math.inf),
              patch.object(Cell, "profile", lambda *_, original=Cell.profile: profile or original(cell, seed))):
            pins = transport.capture(cell, seed, source, work, keep_failed=True)
        self.assertEqual(pins, bend.get("versions", dict(chromium="145.0.0.1")))
        self.timestamps, self.presentation = (json.loads((work / name).read_text())
                                              for name in ("timestamps.json", "evidence/presentation.json"))
        return json.loads((work / "evidence/impairment.report.json").read_text())

    def test_resume_rechecks_the_kernel_evidence_even_with_matching_hashes(self):
        from . import __main__ as runner

        cell = replace(SENDER, adapter=NATIVE["adapter"])
        self.capture(cell, seed=2, **NATIVE)
        work = self.log.parent.parent
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            diagnostic = bundle.Diagnostic(root / "out", False, None, None)
            graded = root / "graded"
            graded.mkdir()
            for name in ("timeline.jsonl", "comparison.mp4"):
                (graded / name).write_bytes(b"test-only")
            (graded / "report.json").write_text(json.dumps(report()))
            hashes = runner.accept(cell, work, graded)
            diagnostic.save(graded, cell, 2, hashes)
            jobs = [(cell, 2)]
            # Recheck the network using the fixture's abbreviated capture clock.
            with patch.object(transport, "POLICY", dict(warmup_s=0.1, duration_s={cell.scenario: 0.1})):
                self.assertEqual(list(diagnostic.pending(jobs, runner.recheck)), [])
                path = diagnostic.output / cell.path / "2"
                impairment = json.loads((path / "impairment.report.json").read_text())
                impairment["seed"] = 3
                (path / "impairment.report.json").write_text(json.dumps(impairment))
                (path / ".verified.json").write_text(json.dumps(diagnostic.receipt(bundle.fingerprint(path))))
                self.assertEqual(list(diagnostic.pending(jobs, runner.recheck)), jobs)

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
                first, last = actual["scored"]
                for reading, due in ((first, 100), (last, 200)):
                    self.assertGreaterEqual(reading["time_ms"], actual["origin_ms"] + due)
                self.assertEqual(actual["verdict"]["scored_ms"], last["time_ms"] - first["time_ms"])
                self.assertLess(actual["verdict"]["scored_bytes"], actual[cell.direction]["bytes"])
                self.assertGreaterEqual(actual["verdict"]["offered_bytes"], actual["verdict"]["scored_bytes"])

    def test_wireless_reverse_netem_seed_is_distinct(self):
        for scenario in ("3g", "lossy-wifi"):
            for base in (SENDER, RECEIVER):
                cell = replace(base, scenario=scenario)
                with self.subTest(cell=cell):
                    profile = cell.profile_data(3)
                    reverse = "down" if cell.direction == "up" else "up"
                    self.assertEqual(netns.netem_seed(profile, cell.direction), 3)
                    self.assertEqual(netns.netem_seed(profile, reverse), 3 ^ 0x5A17)

    def test_wireless_counters(self):
        # A fixed burst avoids depending on delivery of a final control datagram over a lossy link.
        script = """
import json, socket, tomllib
from runner import netns, transport
from runner.matrix import Cell, POLICY
netns.setup("peer", "veth-a", "veth-b")
cell = Cell("webrtc-chrome-p2p", GROUP, SCENARIO, "sender")
profile = tomllib.loads(cell.profile(1))
for way, link in transport.LINKS.items():
    netns.impair(link, profile[way], netns.netem_seed(profile, way))
    link.count_egress()
with socket.socket(type=socket.SOCK_DGRAM) as sock:
    first = transport.reading(start=True)
    sock.setsockopt(socket.IPPROTO_UDP, 103, 1000)  # UDP_SEGMENT
    for _ in range(10):
        sock.sendto(bytes(10000), (netns.PEER_IP, 5000))
    last = transport.reading(start=False)
POLICY["duration_s"][cell.scenario] = 0
report = dict(origin_ms=first["time_ms"] - POLICY["warmup_s"] * 1000, scored=[first, last])
print(json.dumps([transport.scored(cell, report), last["down"]["qdiscs"][1]["options"]]))
"""
        for group, name in (("livetok-parity", "lossy-wifi"), ("bufferbloat", "cellular-deep")):
            with self.subTest(scenario=name):
                args = f"GROUP, SCENARIO = {group!r}, {name!r}\n"
                verdict, reverse = json.loads(in_netns("-c", args + script))
                self.assertEqual(verdict["offered_bytes"], 100 * 1042)
                if name == "lossy-wifi":
                    self.assertLess(verdict["scored_bytes"], verdict["offered_bytes"])
                    self.assertEqual(reverse["seed"], 1 ^ 0x5A17)
                    self.assertAlmostEqual(reverse["loss-random"]["loss"], 0.05)
                else:
                    self.assertEqual(verdict["scored_bytes"], verdict["offered_bytes"])
                    self.assertEqual(reverse["delay"]["jitter"], 0.005)

    def test_one_plane(self):
        """Hand-off times reach the grader delayed exactly once, and a browser's untouched."""
        direct = Cell(NATIVE["adapter"], SENDER.group, SENDER.scenario, "sender")
        for cell, observed in ((SENDER, {}), (direct, NATIVE)):
            with self.subTest(adapter=cell.adapter):
                self.capture(cell, **observed)
                origin = self.timestamps["origin_ms"]
                shown = [entry["capture_ms"] - origin for key in ("video", "audio") for entry in self.timestamps[key]]
                native = self.presentation["source"] == "runner"
                self.assertEqual(native, cell == direct)
                for actual, expected in zip(shown, (200 / 6, 400 / 6, 37) if native else (5, 40, 7), strict=True):
                    self.assertAlmostEqual(actual, expected, 5)
        with self.assertRaisesRegex(ValueError, "invalid presentation time"):
            self.capture(direct, **NATIVE, shown=[-5, 40])

    def test_bent_observations(self):
        for reason, bend in (("bypassed", dict(inflate=2.5)), ("different ICE pairs", dict(remote="127.0.0.1:9")),
                             ("disagree on origin_ms", dict(skew=1))):
            with self.subTest(reason=reason), self.assertRaisesRegex(ValueError, reason):
                self.capture(**bend)
        for origin in (0, 1e15):
            with self.subTest(origin=origin), self.assertRaises(subprocess.CalledProcessError):
                self.capture(origin_ms=origin)
            self.assertIn("not on the capture's monotonic clock", self.log.read_text())

    def test_live_snapshots_do_not_fork(self):
        script = """
import socket, subprocess
from pathlib import Path
from unittest.mock import patch
from runner import netns, transport
netns.setup("peer", "veth-a", "veth-b")
for link in transport.LINKS.values():
    netns.impair(link, {}, 1)
    link.counters()
# A datagram to an unbound port elicits ICMP in the other direction.
with socket.socket(type=socket.SOCK_DGRAM) as sock:
    sock.connect((netns.PEER_IP, 5000))
    sock.send(b"hello")
    try:
        sock.recv(1)
    except ConnectionRefusedError:
        pass
with patch.object(subprocess, "Popen", side_effect=AssertionError("fork during snapshot")):
    stats = Path("/sys/class/net/veth-a/statistics")
    for direction, link in transport.LINKS.items():
        raw = link.counters()
        counter = "tx_bytes" if direction == "up" else "rx_bytes"
        print(raw["link"]["stats64"]["tx"]["bytes"], raw["qdiscs"][0]["bytes"], (stats / counter).read_text().strip())
"""
        samples = in_netns("-c", script).splitlines()
        self.assertEqual(len(samples), 2)
        for line in samples:
            interface, queue, wire = map(int, line.split())
            self.assertGreater(interface, 0)
            self.assertEqual((interface, queue), (wire, wire))

    def test_simultaneous_steps_and_reading_share_one_wakeup(self):
        with tempfile.TemporaryDirectory() as directory:
            work = Path(directory)
            (work / "evidence").mkdir()
            step = ('rate = { bits_per_second = 1000000, burst = 1500, queue = "100ms" }\n'
                    'steps = [{ at = "1s", bits_per_second = 500000 }]')
            (work / "evidence/profile.toml").write_text(
                f'name = "pair"\nshared = true\nseed = 1\n[up]\n{step}\n[down]\n{step}\n')
            def sample(count):
                return dict(link=dict(stats64=dict(tx=dict(bytes=count))), qdiscs=[dict(bytes=count)])

            # Traffic on either side of both steps, none between them.
            links = {way: Mock() for way in transport.LINKS}
            for link in links.values():
                link.counters.side_effect = list(map(sample, [0, 100, 100, 200]))
                link.batch.side_effect = [([], [dict(bytes=0)]), ([dict(bytes=200)], [], [dict(bytes=200)])]

            def watch(*children):
                for clock in (0, 1000):
                    now.return_value = clock
                    yield children
                yield []

            with (patch.object(transport, "LINKS", links), patch.object(transport, "now", return_value=0) as now,
                  patch.object(netns, "now", now),
                  patch.object(transport, "read_origin", return_value=0), patch.object(netns, "watch", watch),
                  patch.object(netns, "check_support"), patch.object(netns, "setup"), patch.object(netns, "impair"),
                  patch.object(netns, "process", side_effect=[nullcontext(Mock(pid=2)), nullcontext(Mock(pid=3))])):
                transport.supervise("fixture", "sender", 0, 1, work, work, work)
            report = json.loads((work / "impairment.json").read_text())
            self.assertEqual(report["pids"], {"peer": 2, "impaired": 3})
            self.assertEqual([step["applied_ms"] for step in report["steps"]], [1000, 1000])
            self.assertEqual([row["time_ms"] for row in report["scored"]], [0, 1000])

    def test_anchored_steps(self):
        cell = Cell(SENDER.adapter, "bufferbloat", "cellular-step", "sender")
        profile = cell.profile(1).replace('"10s"', '"300ms"').replace('"20s"', '"600ms"')
        actual = self.capture(cell, profile=profile, scored_s=0.9, seconds=1.1)
        pids = actual["pids"]
        self.assertEqual(set(pids), {"peer", "impaired"})
        samples = (self.log.parent / "host.jsonl").read_text().splitlines()
        trees = [{p["ns_pid"]: p for p in json.loads(line)["processes"]} for line in samples]
        tree = next(row for row in trees if set(pids.values()) <= row.keys())
        self.assertIsNone(tree[None]["ns_pid"])  # The outer unshare process.
        for pid in pids.values():
            self.assertEqual(tree[pid]["ppid"], tree[1]["pid"])
        for step, at, rate in zip(actual["steps"], (300, 600), (500_000, 2_000_000), strict=True):
            self.assertEqual((step["at_ms"], step["bits_per_second"]), (at, rate))
            self.assertAlmostEqual(step["scheduled_ms"], actual["origin_ms"] + 100 + at)
            self.assertGreaterEqual(step["applied_ms"], step["scheduled_ms"])
        rates = [snap["up"]["qdiscs"][2]["options"]["rate"] * 8 for snap in actual["snapshots"]]
        self.assertEqual(rates, [2_000_000, 500_000, 2_000_000, 2_000_000])
        # A last rate of its own tells the fixture when that step has landed. Whatever else a case leaves
        # pending is a minute away, so no pause of the supervisor can bring it due.
        both = profile.replace("= 2000000 }", "= 3000000 }")
        last = both.replace('    { at = "300ms", bits_per_second = 500000 },\n', "")
        for reason, stepped, scored_s, rate in (
                ("before 2 steps or readings", both.replace('"600ms"', '"60s"'), 90, 500_000),
                ("before 1 steps or readings", last, 90, 3_000_000),
                ("no traffic after the last impairment step", last, 0.5, 3_000_000)):
            with self.subTest(reason=reason):
                with self.assertRaises(subprocess.CalledProcessError):
                    self.capture(cell, profile=stepped, scored_s=scored_s, until_bps=rate)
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
        actual = json.loads(in_netns(FIXTURES / "queue", env={**os.environ, "PYTHONPATH": str(FIXTURES.parents[1])}))
        for cell in matrix():
            if cell.adapter != "webrtc-livekit-sfu" or cell.scenario == "clean":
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
                    self.assertEqual(held["rate"] * 8, rate["bits_per_second"])
                    # tc reports the queue without the one frame in the bucket.
                    frame = netns.FRAME * 8 / rate["bits_per_second"]
                    self.assertAlmostEqual(held["lat"] / 1e6 + frame, netns.duration(config["rate"]["queue"]), 3)
        for name in ("tbf", "batch"):
            with self.subTest(step=name):
                self.assertGreater(actual[name]["held"], 40)
                self.assertEqual(actual[name]["order"], list(range(80)))
        grants = actual["batch"]["options"]
        self.assertEqual(grants["rate"]["rate"] * 8, 1_000_000)
        self.assertEqual((grants["slot"]["packets"], grants["slot"]["min-delay"], grants["slot"]["max-delay"]), (5, 0.02, 0.02))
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
        # Bytes that left plus bytes still queued are what entered, however the sender batched them.
        held, left = actual["accounting"]
        self.assertGreater(held[1], 30 * 1042)
        self.assertEqual(left, [40 * 1042, 0])
        self.assertEqual(sum(held), sum(left))


if __name__ == "__main__":
    unittest.main()
