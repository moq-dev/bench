"""Negative contracts plus live captures across real network namespaces."""

import hashlib
import io
import json
import math
import os
import resource
import select
import signal
import struct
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
from . import bundle, flows, host, netns, presentation, quick, stamped, supervisor, transport, wire
from grader.report import EPOCH, SCHEMA_VERSION
from .matrix import Cell, GROUPS, POLICY, ROWS, SCENARIOS, SEEDS, matrix, scenario_budget
from .testing import Folder, host_log, in_netns, on_linux, receipts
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


def peer(manifest):
    """What the unimpaired role of a merged fixture reported itself."""
    row = transport.ROWS[manifest["adapter"]]
    value = {key: manifest[key] for key in ("adapter", "mode", "topology", "transport", "video_codec", "audio_codec")}
    value["versions"] = {name: manifest["versions"].get(name) for name in row.peer_components}
    sending = manifest["mode"] == "receiver"
    fields = {"encoder", "audio_bitrate_bps", "opus_mode"} if sending else {"decoder", "decoded_sizes"}
    if sending and row.receiver_bytes_role == "peer":
        fields.add("encoded_bytes")
    value.update({key: manifest[key] for key in fields if key in manifest})
    if row.topology == "p2p":
        value["ice_pair"] = dict(local=manifest["ice_pair"]["remote"], remote=manifest["ice_pair"].get("local"))
    if row.topology in ("relay", "sfu"):
        value["server_pid"] = 4
    return value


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
                             video_codec="h264", audio_codec="opus", encoder="OpenH264", decoder="libavcodec", decoded_sizes={"1280x720": 300},
                             h264_profile="42e01f", audio_bitrate_bps=32000, opus_mode=None,
                             versions={"chromium": "145.0.0.1"}, encoded_bytes={"up": 201}, ice_pair=PAIR,
                             quality_limitation_reason="none", cpu_limited_pct=0,
                             quality_limitation_durations=dict(bandwidth=0, cpu=0, none=1, other=0))
        queues = dict(qdiscs=[dict(bytes=0, backlog=0, drops=0), dict(options=dict(seed=1), drops=0)])
        self.impaired = dict(backend="linux-netem", profile="low-bw", seed=1, origin_ms=5000, steps=[],
                             pids=dict(impaired=2, peer=3),
                             flows=[dict(PAIR, interface="veth-a", protocol="udp", up=101, down=9999)],
                             snapshots=[dict(up=queues, down=queues)], up=dict(bytes=101), down=dict(bytes=9999),
                             scored=self.scored("low-bw"))

    def test_playback_topology_is_receiver_only_and_scoped(self):
        row = replace(ROWS["moq-js-relay"], transport="hls-tcp", topology="playback-relay",
                      supported_scenarios=("clean", "av-bloat", "cellular-step"), can_decoupled=False)
        with patch.dict(ROWS, {"playback": row}):
            found = [cell for cell in matrix() if cell.adapter == "playback"]
        self.assertEqual({(cell.scenario, cell.mode) for cell in found},
                         {("clean", "receiver"), ("av-bloat", "receiver"), ("cellular-step", "receiver")})

    def test_hls_byte_floor_counts_all_established_connections(self):
        row = replace(ROWS["moq-js-relay"], transport="hls-tcp")
        report = {"flows": [
            dict(local="10.231.0.1:4000", remote="10.231.0.2:5000", interface="veth-a", protocol="tcp", established=True, down=40, up=1),
            dict(local="10.231.0.1:4001", remote="10.231.0.2:5000", interface="veth-a", protocol="tcp", established=True, down=35, up=1),
            dict(local="10.231.0.1:4002", remote="10.231.0.2:5000", interface="veth-a", protocol="tcp", established=True, down=25, up=1),
        ]}
        cell = replace(SENDER, mode="receiver")
        with patch.dict(ROWS, {SENDER.adapter: row}):
            self.assertEqual(transport.media_flow_bytes(cell, report), 100)

    @unittest.skipUnless("tcp-bloat" in POLICY["duration_s"], "Epoch 2 only")
    def test_CrossTrafficScore_accounts_for_media_at_queue_boundaries(self):
        cell = Cell("webrtc-chrome-p2p", "bufferbloat", "tcp-bloat", "sender")

        def filters(media, cross):
            def item(pref, value):
                return dict(pref=pref, options=dict(actions=[dict(stats=dict(bytes=value, packets=1))]))
            return [item(10, cross), item(11, cross), item(20, media)]

        first = dict(time_ms=5000 + 1000 * POLICY["warmup_s"],
                     up=dict(qdiscs=[dict(bytes=0, backlog=100, drops=0)],
                             egress_filters=filters(1000, 400), filters=[]),
                     down=dict(qdiscs=[dict(bytes=0, backlog=0, drops=0)],
                               egress_filters=filters(0, 0), ingress_filters=filters(850, 400), filters=[]))
        last = dict(time_ms=first["time_ms"] + 35_000,
                    up=dict(qdiscs=[dict(bytes=0, backlog=50, drops=0)],
                            egress_filters=filters(5000, 800), filters=[]),
                    down=dict(qdiscs=[dict(bytes=0, backlog=0, drops=0)],
                              egress_filters=filters(0, 0), ingress_filters=filters(4600, 800), filters=[]))
        verdict = transport.scored(cell, dict(origin_ms=5000, scored=[first, last]))
        self.assertEqual(verdict["scored_bytes"], 3700)
        self.assertEqual(verdict["offered_bytes"], 4000)

    @unittest.skipUnless("tcp-bloat" in POLICY["duration_s"], "Epoch 2 only")
    def test_CrossTrafficScore_step_options_and_receiver_mirror(self):
        from .__main__ import step_options
        sender = Cell("webrtc-chrome-p2p", "bufferbloat", "tcp-bloat", "sender")
        receiver = replace(sender, mode="receiver")
        sender_cross = sender.profile_data(1)["up"]["cross_traffic"]
        receiver_cross = receiver.profile_data(1)["down"]["cross_traffic"]
        self.assertEqual(receiver_cross, sender_cross)

        (self.root / "evidence").mkdir()
        (self.root / "evidence/impairment.report.json").write_text(json.dumps(dict(
            origin_ms=5000,
            cross_traffic=dict(scheduled_start_ms=15000, scheduled_stop_ms=30000),
        )))
        self.assertEqual(step_options(receiver, self.root),
                         ("--drop-ms", "10000", "--recovery-ms", "25000"))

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
        manifest = self.manifest if "peer" in self.manifest else dict(self.manifest, peer=peer(self.manifest))
        return transport.verify(cell, 1, manifest, self.impaired, dict(origin_ms=origin))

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

    def test_peer_evidence_matches_the_merged_manifest(self):
        peer_seen = peer(self.manifest)
        self.manifest["peer"] = peer_seen
        self.verify()
        for bad, field in ((None, "peer"), ({}, "peer.adapter"), (dict(peer_seen, transport="quic"), "peer.transport"),
                           (dict(peer_seen, mode="receiver"), "peer.mode"), (dict(peer_seen, topology="sfu"), "peer.topology"),
                           (dict(peer_seen, synthetic=False), "peer"), (dict(peer_seen, peer={}), "peer"),
                           (dict(peer_seen, versions=None), "peer.versions"), (dict(peer_seen, versions={}), "peer.versions"),
                           (dict(peer_seen, versions=peer_seen["versions"] | {"extra": "1.2.3"}), "peer.versions"),
                           (dict(peer_seen, versions={"chromium": "9.9.9"}), "peer.versions"),
                           (dict(peer_seen, video_codec="vp8"), "peer.video_codec"), (dict(peer_seen, unmerged=1), "peer.unmerged"),
                           (dict(peer_seen, ice_pair=PAIR), "ice_pair"), (dict(peer_seen, ice_pair=None), "ice_pair")):
            with self.subTest(bad=bad), patch.dict(self.manifest, peer=bad), self.assertRaisesRegex(ValueError, f"field={field} "):
                self.verify()
        for pins in (None, {}, self.manifest["versions"] | {"extra": "1.2.3"}):
            with self.subTest(pins=pins), patch.dict(self.manifest, versions=pins), self.assertRaisesRegex(ValueError, "field=versions "):
                self.verify()

    def test_diagnostic_accepts_active_local_moq_revision_only(self):
        cell = Cell("moq-native-direct", "livetok-parity", "low-bw", "sender")
        self.manifest.update(adapter=cell.adapter, transport="quic", topology="direct", versions={"moq": "unpinned"},
                             hop=PAIR)
        with patch.dict(os.environ, {"BENCH_MOQ_REVISION": "unpinned"}):
            self.manifest["peer"] = peer(self.manifest)
            with self.assertRaisesRegex(ValueError, "moq|pin"):
                transport.verify(cell, 1, self.manifest, self.impaired, {"origin_ms": 5000})
            transport.verify(cell, 1, self.manifest, self.impaired, {"origin_ms": 5000}, diagnostic=True)

    def test_diagnostic_rejects_unpinned_non_moq_component(self):
        self.manifest["versions"] = {"chromium": "unpinned"}
        with patch.dict(os.environ, {"BENCH_MOQ_REVISION": "unpinned"}), self.assertRaisesRegex(ValueError, "chromium|pin"):
            transport.verify(SENDER, 1, self.manifest, self.impaired, {"origin_ms": 5000}, diagnostic=True)

    def test_quick_plan_and_paired_summary(self):
        self.assertTrue(set(quick.VOICE_PROFILES) <= set(voice_profiles()))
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
        output = self.root / "quick"
        with (patch.object(quick.av_runner, "run") as av_run, patch.object(quick.voice_runner, "run_voice") as voice_run,
              patch("sys.stdout", new=io.StringIO())):
            quick.run_quick(output, baseline=True, compare=previous, resume=True, keep_failed=True)
            av_run.assert_called_once_with(output / "av", adapter=("moq-native-direct", "webrtc-chrome-p2p"),
                                           scenario=quick.AV_SCENARIOS, seeds=(1,), keep_failed=True, resume=True)
            voice_run.assert_called_once_with(output / "voice", adapter=("moq-js-direct", "webrtc-chrome-tuned"),
                                              profile=quick.VOICE_PROFILES, seeds=(1,), keep_failed=True, resume=True)
            result = json.loads((output / "quick.json").read_text())
            cell = result["av"]["moq-native-direct"]["cellular-step/sender"]
            self.assertEqual(cell["vmaf"], {"old": 89, "new": 90, "delta": 1})
            self.assertEqual(cell["freeze"], {"old": 1, "new": 1, "delta": 0})
            call = result["voice"]["moq-js-direct"]["blackout-1500-mid"]
            self.assertEqual(call["WER"], {"old": None, "new": 0.1, "delta": None})
            quick.run_quick(output, suite="av", resume=True)
            result = json.loads((output / "quick.json").read_text())
            self.assertEqual(result["voice"], {})
            self.assertEqual(result["av"]["moq-native-direct"]["cellular-step/sender"]["vmaf"],
                             {"old": None, "new": 90, "delta": None})
        failed = self.root / "quick/av.failed/graded/report.json"
        failed.parent.mkdir(parents=True)
        failed.write_text(json.dumps({"video": {"vmaf": {"mean": 1}}}))
        self.assertNotIn("invalid A/V quick report path", render_summary(self.root / "quick"))

    def test_quick_follows_the_active_epoch(self):
        script = "import json; from runner import quick; print(json.dumps([quick.VOICE_PROFILES, [name for name, _ in quick.VOICE_METRICS]]))"
        environment = {name: value for name, value in os.environ.items() if name != "BENCH_VOICE_EPOCH"}
        found = json.loads(subprocess.run([sys.executable, "-c", script], cwd=Path(__file__).parents[1], env=environment,
                                          check=True, capture_output=True, text=True).stdout)
        self.assertEqual(found[0][2], "tts-blackout-1500-mid")
        self.assertIn("added delay (ms)", found[1])
        retired = subprocess.run([sys.executable, "-c", script], cwd=Path(__file__).parents[1],
                                 env=environment | {"BENCH_VOICE_EPOCH": "3"}, capture_output=True, text=True)
        self.assertNotEqual(retired.returncode, 0)
        self.assertIn("not an active or staged Voice epoch", retired.stderr)

    def test_quick_summary_filters_selected_plan(self):
        extra = self.root / "quick/voice/moq-js-direct/blackout-1500-mid/sender/1/report.json"
        extra.parent.mkdir(parents=True, exist_ok=True)
        extra.write_text(json.dumps({"suite": "voice", "uplink": {}, "downlink": {}}))
        summary = render_summary(self.root / "quick", plan=select_plan("av"))
        self.assertNotIn("reply coverage", summary)
        self.assertNotIn("moq-js-direct", summary)

    def test_quick_rejects_voice_reports_from_another_epoch(self):
        report_path = self.root / "quick/voice/moq-js-direct/clean/sender/1/report.json"
        report_path.parent.mkdir(parents=True)
        other = 3 if quick.registry.SELECTED.number != 3 else 4
        report_path.write_text(json.dumps({"suite": "voice", "epoch": other, "uplink": {}, "downlink": {}}))
        with self.assertRaisesRegex(ValueError, "belongs to epoch"):
            collect_metrics(self.root / "quick")

    def test_quick_av_does_not_unpack_voice_model(self):
        with (patch.object(sys, "argv", ["quick", "--suite", "av"]),
              patch.object(quick, "check_support"), patch.object(quick, "exclusive", return_value=nullcontext()),
              patch.object(quick, "run_quick", autospec=True), patch.object(quick.voice_runner, "model_dir") as model,
              patch.object(quick.perceptual, "prefetch") as prefetch):
            quick.main()
        model.assert_not_called()
        prefetch.assert_called_once_with(None)

    def test_quick_av_epoch_uses_av_registry(self):
        with (patch.object(sys, "argv", ["quick", "--suite", "av", "--epoch", "2"]),
              patch.object(os, "execve") as execve, patch.object(quick.registry, "choose") as voice_choose,
              patch.object(quick, "check_support"), patch.object(quick, "exclusive", return_value=nullcontext()),
              patch.object(quick, "run_quick", autospec=True), patch.object(quick.perceptual, "prefetch")):
            quick.main()
        voice_choose.assert_not_called()
        execve.assert_called_once()
        self.assertEqual(execve.call_args.args[2]["BENCH_AV_EPOCH"], "2")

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

    def test_selected_ice_pair_requires_media_on_the_exact_flow(self):
        flow, = self.impaired["flows"]
        self.manifest["peer"] = peer(self.manifest)
        with patch.dict(self.manifest["peer"], ice_pair=PAIR), self.assertRaisesRegex(ValueError, "different ICE pairs"):
            self.verify()
        for flows in (None, [], [dict(flow, local="10.231.0.1:1")], [dict(flow, remote="10.231.0.2:2")],
                      [dict(flow, up=100)], [dict(flow, up=1), dict(flow, local="10.231.0.1:2")]):
            with self.subTest(flows=flows), patch.dict(self.impaired, flows=flows), self.assertRaises(ValueError):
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

        def measure(stage, jobs, *args, diagnostic, **kwargs):
            measured.extend(jobs)
            self.assertEqual(diagnostic.output, output)
            self.assertEqual(diagnostic.keep_failed, "--keep-failed" in flags)

        def video(path):
            seconds = int(path.parent.name)
            return range(seconds * runner.FPS)

        for flags in (["--suite", "bufferbloat"], ["--preset", "game-stream", "--adapter", "webrtc-chrome-p2p", "--scenario", "av-bloat"],
                      ["--mode", "receiver"], ["--seed", "2", "--seed", "3"],
                      ["--keep-failed"], ["--resume"],
                      ["--adapter", "moq-native-direct", "--adapter", "webrtc-chrome-p2p",
                       "--scenario", "low-bw", "--scenario", "3g", "--scenario", "3g", "--seed", "1"]):
            output, measured = self.root / flags[0], []
            with (self.subTest(flags=flags), patch.object(sys, "argv", ["runner", str(output), *flags]),
                  patch.object(runner.perceptual, "prefetch"), patch.object(runner, "exclusive"),
                  patch.object(runner, "check_support"),
                  patch.object(runner, "build"), patch.object(runner, "Video", video),
                  patch.object(runner, "av_inputs", return_value=nullcontext(self.root)), patch.object(runner, "measure", measure),
                  patch.object(runner, "index", side_effect=AssertionError("diagnostic publication"))):
                runner.main()
                self.assertTrue(measured)
                if flags.count("--adapter") == 2:
                    self.assertCountEqual([(cell.adapter, cell.scenario, seed) for cell, seed in measured],
                                          [(name, scenario, 1) for name in ("moq-native-direct", "webrtc-chrome-p2p")
                                           for scenario in ("clean", "low-bw", "3g")])
                else:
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
            with self.assertRaisesRegex(ValueError, "due_ms=55000 actual_ms=54999 delta_ms=-1 limit_ms=1000"):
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
        shared = dict(adapter=SENDER.adapter, mode="sender", topology="p2p", transport="webrtc-udp",
                      versions=dict(chromium="1.2.3"), video_codec="h264", audio_codec="opus")
        near = dict(shared, encoder="x264", audio_bitrate_bps=32000, opus_mode=None, encoded_bytes={"up": 201}, ice_pair=PAIR)
        far = dict(shared, decoder="lavc", decoded_sizes={}, receiver={"presentation": BROWSER},
                   ice_pair=dict(local=PAIR["remote"], remote=PAIR["local"]))
        merged = transport.merge(SENDER, near, far)
        self.assertEqual((merged["ice_pair"], merged["encoder"], merged["decoder"]), (PAIR, "x264", "lavc"))
        self.assertEqual(merged["versions"], shared["versions"])
        self.assertEqual(merged["peer"], far)
        with self.assertRaisesRegex(ValueError, "roles selected different ICE pairs") as wrong_pair:
            transport.merge(SENDER, near, {**far, "ice_pair": PAIR})
        self.assertIn(f"expected={far['ice_pair']} actual={PAIR}", str(wrong_pair.exception))
        for key, value in (("mode", "receiver"), ("versions", dict(chromium="9.9.9")), ("ice_pair", None),
                           ("video_codec", "vp8"), ("audio_codec", "aac")):
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, "roles"):
                transport.merge(SENDER, near, {**far, key: value})
        for role in (near, far):
            for key in ("adapter", "mode", "topology", "transport", "versions"):
                with self.subTest(key=key), patch.dict(role), self.assertRaisesRegex(ValueError, key):
                    del role[key]
                    transport.merge(SENDER, near, far)
            for bad in (dict(synthetic=False), dict(versions={}), dict(versions=dict(chromium="1.2.3", extra="1.2.3")), dict(peer={})):
                with self.subTest(bad=bad), patch.dict(role, bad), self.assertRaises(ValueError):
                    transport.merge(SENDER, near, far)
        for role, field in ((near, "encoder"), (near, "opus_mode"), (far, "decoded_sizes"), (far, "decoder")):
            with patch.dict(role), self.assertRaisesRegex(ValueError, field):
                del role[field]
                transport.merge(SENDER, near, far)
        # Identical duplicate observations are still from the wrong end.
        for role, fields in ((near, ("decoder", "decoded_sizes", "receiver", "latency_budget")),
                             (far, ("encoder", "audio_bitrate_bps", "opus_mode", "publisher_reports", "encoded_bytes",
                                    "quality_limitation_durations", "quality_limitation_reason", "cpu_limited_pct"))):
            for key in fields:
                with self.subTest(key=key), patch.dict(role, {key: merged.get(key)}), self.assertRaisesRegex(ValueError, key):
                    transport.merge(SENDER, near, far)

    def test_sfu_ownership(self):
        for adapter in ("webrtc-livekit-sfu", "webrtc-mediasoup-sfu"):
            for mode in ("sender", "receiver"):
                cell = replace(SENDER, adapter=adapter, mode=mode)
                shared = dict(adapter=adapter, mode=mode, topology="sfu", transport="webrtc-udp")
                versions = {"chromium": "1.2.3"}
                if adapter == "webrtc-mediasoup-sfu":
                    versions["mediasoup-client"] = "3.29.0"
                near = dict(shared, versions=versions, ice_pair=PAIR)
                server = "livekit" if adapter == "webrtc-livekit-sfu" else "mediasoup"
                far = dict(shared, versions=versions | {server: "1.2.3"}, server_pid=4, simulcast={"sfu_rids": []},
                           ice_pair=dict(local="127.0.0.1:1", remote="127.0.0.1:2"))
                sender, receiver = (near, far) if mode == "sender" else (far, near)
                sender.update(encoder="x264", audio_bitrate_bps=32000, opus_mode=None)
                sender.setdefault("simulcast", {}).update(encodings=[], sdp_rids=[], sdp_video_codecs=[], layers=[])
                receiver.update(decoder="lavc", decoded_sizes={})
                owner, other = (near, far) if mode == "sender" or server == "livekit" else (far, near)
                owner["encoded_bytes"] = {cell.direction: 201}
                with self.subTest(cell=cell):
                    self.assertEqual(transport.merge(cell, near, far)["ice_pair"], PAIR)
                    for role, bad in ((near, dict(server_pid=4)), (far, dict(versions=versions)),
                                      (other, dict(encoded_bytes=owner["encoded_bytes"])),
                                      (near, dict(simulcast={"sfu_rids": []})), (receiver, dict(simulcast={"layers": []}))):
                        with patch.dict(role, bad), self.assertRaises(ValueError):
                            transport.merge(cell, near, far)
                    # Moving the counter to the wrong end must also fail when no duplicate exists.
                    other["encoded_bytes"] = owner.pop("encoded_bytes")
                    with self.assertRaisesRegex(ValueError, "encoded_bytes"):
                        transport.merge(cell, near, far)

    def test_relay_ownership(self):
        cell = replace(RECEIVER, adapter="moq-native-relay")
        shared = dict(adapter=cell.adapter, mode="receiver", topology="relay", transport="quic")
        near = dict(shared, versions={"moq": transport.MOQ_REV}, hop=PAIR, decoder="lavc", decoded_sizes={},
                    ladder={"catalog_renditions": []})
        far = dict(shared, versions={"moq": transport.MOQ_REV, "moq-relay": transport.MOQ_REV}, server_pid=4,
                   encoder="x264", audio_bitrate_bps=32000, opus_mode=None, ladder={"active_renditions": []},
                   encoded_bytes={"down": 201})
        self.assertEqual(transport.merge(cell, near, far)["ladder"], near["ladder"] | far["ladder"])
        for role, bad in ((near, dict(ladder=far["ladder"])), (far, dict(ladder=near["ladder"])),
                          (near, dict(encoded_bytes={"down": 1})), (far, dict(versions=near["versions"])),
                          (far, dict(encoded_bytes={"up": 201}))):
            with self.subTest(bad=bad), patch.dict(role, bad), self.assertRaises(ValueError):
                transport.merge(cell, near, far)

    def test_native_resolution(self):
        shown = {"1280x720": 298, "640x360": 2}
        bundle.native_resolution(shown, dict(shown))
        bundle.native_resolution({}, {})
        # The third entry has the right total but moves a frame to another layer.
        for sizes in ({}, None, {"640x360": 1, "1280x720": 299}, {"640x360": 2, "1280x720": 297},
                      {"640x360": -1, "1280x720": 301}, {"bad": 300}):
            with self.subTest(sizes=sizes), self.assertRaisesRegex(ValueError, "decoded_sizes"):
                bundle.native_resolution(shown, sizes)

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
            with self.subTest(key=key), patch.dict(good[section], {key: value}), self.assertRaises(ValueError) as raised:
                bundle.clean(good, bundle.metrics(good))
            if key == "audio_coverage_pct":
                self.assertIn("got 97.99", str(raised.exception))

    def test_rejected_seeds_say_what_they_scored(self):
        from . import __main__ as runner
        cell = Cell("moq-js-direct", "bufferbloat", "clean", "sender")
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            work, destination = root / "work", root / "graded"
            (work / "evidence").mkdir(parents=True)
            destination.mkdir()
            bad = report()
            bad["audio"]["audio_coverage_pct"] = 96.5
            (destination / "report.json").write_text(json.dumps(bad))
            for name in bundle.TRANSPORT:
                (work / "evidence" / name).write_text("{}")
            (work / "evidence/adapter.json").write_text(json.dumps({"player": {"audio": {"underruns": 2, "skips": 1}}}))
            with (patch.object(runner, "verify_seed", side_effect=ValueError("void")),
                  self.assertRaisesRegex(ValueError, "void") as raised):
                runner.accept(cell, 2, work, destination)
            note, = raised.exception.__notes__
            self.assertIn("cell=moq-js-direct/bufferbloat/clean/sender seed=2", note)
            self.assertIn("'audio.audio_coverage_pct': 96.5", note)
            self.assertIn("'skips': 1", note)
            # Broken evidence must not replace the reason for the rejection.
            (destination / "report.json").write_text("{}")
            (destination / "adapter.json").write_text("[]")
            self.assertIn("summary={} player=None", runner.rejection(cell, 2, destination))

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
        for floor in (None, 201, 200.0, True):
            with patch.dict(self.manifest["latency_budget"], applied_min_ms=floor), self.assertRaisesRegex(ValueError, "applied_min_ms"):
                self.verify(game)
        with patch.dict(self.manifest["latency_budget"]), self.assertRaisesRegex(ValueError, "applied_max_ms"):
            del self.manifest["latency_budget"]["applied_max_ms"]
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
        # Stock MoQ only enforces a fixed delay, including a fixed zero.
        native = replace(game, adapter=NATIVE["adapter"])
        self.assertFalse(ROWS[native.adapter].supports_budget(200, 1000))
        self.assertTrue(ROWS[native.adapter].supports_budget(1000, 1000))
        self.manifest.update(NATIVE, hop=self.manifest.pop("ice_pair"))
        for low, high in ((None, 500), (200, None), (200, 1000), (1000, 1000), (0, 0)):
            cell = replace(native, min_latency_ms=low, max_latency_ms=high)
            fixed = low if low == high else None
            budget = dict(requested_min_ms=low, requested_max_ms=high, applied_min_ms=fixed, applied_max_ms=fixed)
            self.manifest["latency_budget"] = budget
            self.verify(cell)
            for field in ("applied_min_ms", "applied_max_ms"):
                for wrong in ((None, fixed + 1) if fixed is not None else (low or high,)):
                    with self.subTest(cell=cell, field=field), patch.dict(budget, {field: wrong}), self.assertRaisesRegex(ValueError, field):
                        self.verify(cell)
            with patch.dict(budget, applied_min_ms=200, applied_max_ms=1000), self.assertRaises(ValueError):
                self.verify(cell)
        # Diagnostic overrides with an inverted latency range are rejected up front.
        from . import __main__ as runner_main
        with self.assertRaisesRegex(ValueError, "must not exceed"):
            runner_main.run(self.root / "inv", adapter="webrtc-chrome-p2p", scenario="av-bloat", min_latency_ms=1200, max_latency_ms=100)
        with self.assertRaisesRegex(ValueError, "empty matrix"):
            runner_main.run(self.root / "skip", adapter=native.adapter, scenario="does-not-exist")

    def test_lock_and_contention(self):
        with patch.object(host, "LOCK", self.root / "lock"), host.exclusive():
            with self.assertRaises(BlockingIOError), host.exclusive():
                self.fail("two concurrent runs")
        samples = [dict(time_ns=i * 10**9, cpu_s=96*i, idle_s=4*i, steal_s=0, used_bytes=0,
                        max_wait=dict(wait_ms=host.MAX_WAIT_MS)) for i in range(3)]
        adapter = Mock(returncode=None, pid=os.getpid())
        with self.assertRaisesRegex(host.ContendedHost, "saturation"):
            host.monitor(adapter, self.root / "host.jsonl", 5, Mock(side_effect=samples))
        adapter.poll.side_effect = lambda: setattr(adapter, "returncode", 0)
        host.monitor(adapter, self.root / "spike.jsonl", 5, Mock(side_effect=samples[:2]))
        finished = Mock(returncode=0, pid=os.getpid())
        with self.assertRaisesRegex(host.ContendedHost, "waited"):
            host.monitor(finished, self.root / "final-wait.jsonl", 5,
                         Mock(return_value=dict(samples[0], max_wait=dict(wait_ms=host.MAX_WAIT_MS + 1))))
        failed = Mock(returncode=1, pid=os.getpid())
        with self.assertRaises(subprocess.CalledProcessError):
            host.monitor(failed, self.root / "failed.jsonl", 5,
                         Mock(return_value=dict(samples[0], max_wait=dict(wait_ms=host.MAX_WAIT_MS + 1))))

        for name, reason in (("host", "saturation"), ("final-wait", "waited")):
            with self.assertRaisesRegex(host.ContendedHost, reason):
                host.verify_log(self.root / f"{name}.jsonl", 5)
        host.verify_log(self.root / "spike.jsonl", 5)

    def test_host_log_requires_complete_monotonic_counters(self):
        path = self.root / "host.jsonl"
        path.write_text("")
        with self.assertRaisesRegex(ValueError, "empty"):
            host.verify_log(path, 5)
        row = dict(time_ns=1, cpu_s=1, idle_s=1, steal_s=1, used_bytes=100, max_wait=dict(wait_ms=host.MAX_WAIT_MS))
        path.write_text(host_log(idle=5, wait=host.MAX_WAIT_MS))
        host.verify_log(path, 5)
        path.write_text(json.dumps(dict(row, max_wait=dict(wait_ms=host.MAX_WAIT_MS + 1, name="untrusted thread"))))
        with self.assertRaisesRegex(host.ContendedHost, "waited") as caught:
            host.verify_log(path, 5)
        self.assertNotIn("untrusted thread", str(caught.exception))
        for change in [dict(time_ns=1), dict(time_ns=0), dict(time_ns=2.0), dict(time_ns=True),
                       dict(max_wait={}), dict(max_wait=dict(wait_ms=-1)), dict(max_wait=dict(wait_ms=math.nan)),
                       dict(used_bytes=-1), dict(used_bytes=math.inf), dict(cpu_s=True), dict(idle_s=math.nan),
                       dict(cpu_s=0), dict(idle_s=0), dict(steal_s=0)]:
            with self.subTest(change=change), self.assertRaises(ValueError):
                path.write_text(json.dumps(row) + "\n" + json.dumps(dict(row, time_ns=2) | change))
                host.verify_log(path, 5)

    def test_fingerprint_checks_every_directory_and_file(self):
        path = self.root / SENDER.path / "1"
        path.mkdir(parents=True)
        file = path / "adapter.json"
        file.write_text("{}")
        for target in (self.root / SENDER.adapter, path.parent, path, file):
            with self.subTest(target=target):
                saved = target.rename(target.with_suffix(".saved"))
                target.symlink_to(saved)
                with self.assertRaises(ValueError):
                    bundle.fingerprint(path, (file.name,), root=self.root)
                target.unlink()
                saved.rename(target)
        (self.root / "link").hardlink_to(file)
        with self.assertRaises(ValueError):
            bundle.fingerprint(path, (file.name,), root=self.root)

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

    def test_prefetch_uses_a_cache_lock_during_capture(self):
        import fcntl
        from . import prefetch

        cache = self.root / "cache"

        def check_lock(*_):
            with (cache / ".prefetch.lock").open() as lock, self.assertRaises(BlockingIOError):
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)

        with (patch.object(host, "LOCK", self.root / "host.lock"), host.exclusive(),
              patch.object(prefetch, "prefetch", side_effect=check_lock) as called):
            prefetch.main(["--suite", "av", "--cache", str(cache)])
        called.assert_called_once_with("av", cache)
        with (cache / ".prefetch.lock").open() as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def test_prefetch_and_voice_share_one_model_extraction(self):
        from concurrent.futures import ThreadPoolExecutor
        from grader.voice import model

        def extract(archive, folder):
            staged = folder / model.MODEL_DIR
            staged.mkdir()
            for name in ("encoder.int8.onnx", "decoder.int8.onnx", "joiner.int8.onnx", "tokens.txt"):
                (staged / name).write_text("model")
            return staged

        with (patch.object(model, "fetch"), patch.object(model, "_safe_extract", side_effect=extract) as unpack,
              ThreadPoolExecutor(2) as pool):
            first, second = pool.map(model.model_dir, [self.root, self.root])
        unpack.assert_called_once()
        self.assertEqual(first, second)
        self.assertEqual((first / "tokens.txt").read_text(), "model")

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
        with self.assertRaisesRegex(ValueError, "expected media endpoint"):
            self.verify(cell)
        self.manifest["hop"]["local"] = PAIR["local"]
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

    def test_seed_replays_browser_observations_and_native_phase(self):
        native = replace(SENDER, adapter=NATIVE["adapter"])
        shown, _ = self.present(native, seed=2)
        presentation.verify_presentation(native, 2, {}, self.impaired, shown, 2)
        with self.assertRaisesRegex(ValueError, "delays"):
            presentation.verify_presentation(native, 1, {}, self.impaired, shown, 2)
        shown, _ = self.present(SENDER, observed=dict(BROWSER))
        for bad in (dict(audio_output_ms=10), dict(playing_refresh_ms=33), dict(decoded_frames=1)):
            observed = dict(BROWSER, **bad)
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                presentation.verify_presentation(SENDER, 1, dict(receiver=dict(presentation=observed)),
                                                 self.impaired, dict(shown, observed=observed), 2)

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
class RunQueue(Folder):
    """Starve only the code under test, on one core."""

    def setUp(self):
        super().setUp()
        self.log = self.root / "host.jsonl"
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
        self.assertTrue(all(row["steal_s"] >= 0 for row in rows))
        # It waited far past the limit all the same.
        self.assertGreater(max(proc["wait_s"] for row in rows for proc in row["processes"]), 10 * host.MAX_WAIT_MS / 1000)

    def python(self, script, *args):
        """Run a script until the test ends, or for 20 s if this process dies first."""
        script = "import os, signal, sys, time\nsignal.alarm(20)\n" + script
        process = subprocess.Popen([sys.executable, "-c", script, *map(str, args)], stdin=subprocess.PIPE,
                                   stdout=subprocess.PIPE, bufsize=0)
        self.addCleanup(process.__exit__, None, None, None)
        self.addCleanup(process.kill)
        self.assertEqual(process.stdout.read(1), b"0")
        return process

    def asleep(self, process):
        return Path(f"/proc/{process.pid}/stat").read_text().rpartition(")")[2].split()[0] != "R"

    def hog(self, core):
        """Keep one core busy, and this process off it."""
        if len(self.cpus) == 1:
            self.skipTest("requires a second core")
        os.sched_setaffinity(0, self.cpus - {core})
        self.python("os.sched_setaffinity(0, {int(sys.argv[1])}); os.write(1, b'0')\nwhile True: pass", core)

    def test_sleep_booked_as_a_wait(self):
        """Linux 6.12 and later book a sleep as a wait if the thread changes cores early in it."""
        busy = min(self.cpus)
        self.hog(busy)
        other = min(self.cpus - {busy})
        child = self.python("""
os.write(1, b"0")
while os.read(0, 1):
    os.sched_setaffinity(0, {int(sys.argv[1])})
    end = time.thread_time() + 0.0015
    while time.thread_time() < end: pass
    os.write(1, b"1")
    os.read(0, 1)
    os.write(1, b"2")
""", busy)
        made_up = 0
        with host.Waits(child.pid, 5) as waits:
            thread = waits.threads[child.pid]
            for i in range(80):
                child.stdin.write(b"1")
                self.assertEqual(child.stdout.read(1), b"1")
                while not self.asleep(child):
                    pass
                os.sched_setaffinity(child.pid, {other})
                time.sleep(0.03 + i % 8 / 2000)  # It depends on where in a 4 ms tick each round falls.
                began = time.monotonic_ns()
                waits.scan()
                booked, counted = thread.waited, waits.wait_ns.get(child.pid, 0)
                child.stdin.write(b"2")
                self.assertEqual(child.stdout.read(1), b"2")
                waits.scan()
                # The thread still slept at `began`, and has answered by now. It cannot have waited longer.
                possible = time.monotonic_ns() - began
                booked, counted = thread.waited - booked, waits.wait_ns[child.pid] - counted
                self.assertLessEqual(counted, possible)
                if booked > 1e6 * host.MAX_WAIT_MS + possible:
                    made_up += 1
                    self.assertIn(child.pid, waits.watched)
                if made_up == 3:
                    return
        self.skipTest("this kernel books no sleep as a wait")

    def test_sleep_of_a_new_thread_booked_as_a_wait(self):
        """A thread's first sleep is no wait either, whether or not a scan falls into it."""
        busy = min(self.cpus)
        self.hog(busy)
        other = min(self.cpus - {busy})
        child = self.python("""
import struct, threading
def sleeper():
    os.sched_setaffinity(0, {int(sys.argv[1])})
    end = time.thread_time() + 0.001
    while time.thread_time() < end: pass
    os.write(1, struct.pack("i", threading.get_native_id()))
    os.read(0, 1)
    os.write(1, b"2")
    os.read(0, 1)
os.write(1, b"0")
while os.read(0, 1):
    thread = threading.Thread(target=sleeper)
    thread.start()
    thread.join()
""", busy)
        made_up = [0, 0]
        with host.Waits(child.pid, 5) as waits:
            for i in range(80):
                began = time.monotonic_ns()
                waits.scan()
                child.stdin.write(b"1")
                tid, = struct.unpack("i", child.stdout.read(4))
                while Path(f"/proc/{tid}/stat").read_text().rpartition(")")[2].split()[0] == "R":
                    pass
                os.sched_setaffinity(tid, {other})
                time.sleep(0.03 + i % 8 / 2000)
                scanned, booked, counted = i % 2, 0, 0
                if scanned:
                    began = time.monotonic_ns()
                    waits.scan()
                    booked, counted = waits.threads[tid].waited, sum(ns for *_, ns in waits.threads[tid].waits)
                child.stdin.write(b"2")
                self.assertEqual(child.stdout.read(1), b"2")
                waits.scan()
                # The thread slept, or did not exist, at `began`. It cannot have waited longer since.
                possible = time.monotonic_ns() - began
                thread = waits.threads[tid]
                booked, counted = thread.waited - booked, sum(ns for *_, ns in thread.waits) - counted
                self.assertLessEqual(counted, possible)
                if booked > 1e6 * host.MAX_WAIT_MS + (possible if scanned else 0) and 2 * booked > possible:
                    made_up[scanned] += 1
                    self.assertIn(tid, waits.watched)
                child.stdin.write(b"3")
                if all(made_up):
                    return
        self.skipTest(f"this kernel booked too few sleeps as waits: {made_up}")

    def test_new_thread_starved_from_outside(self):
        """Threads that each live for less than 100 ms are starved all the same."""
        core = min(self.cpus)
        self.hog(core)
        child = self.python("""
import threading
def work():
    end = time.thread_time() + 0.03
    while time.thread_time() < end: pass
os.sched_setaffinity(0, {int(sys.argv[1])})
os.write(1, b"0")
while True:
    thread = threading.Thread(target=work)
    thread.start()
    thread.join()
""", core)
        starved = set()
        # A host with one core has nothing to deny, so the hog's CPU must explain the wait.
        with patch.object(os, "cpu_count", return_value=1), host.Waits(child.pid, 5) as waits:
            waits.cpus = {core}  # As if the runner had left it only this one.
            end = time.monotonic() + 10
            while len(starved) < 3 and time.monotonic() < end:
                for _ in range(10):
                    time.sleep(host.SCAN_S)
                    waits.scan()
                waits.judge()
                if (worst := waits.take())["wait_ms"] > host.MAX_WAIT_MS:
                    starved.add(worst["tid"])
        self.assertEqual(len(starved - {child.pid}), len(starved))
        self.assertEqual(len(starved), 3)

    def test_burst_by_itself(self):
        """A capture's threads that queue behind each other blame nobody, whatever the host's own counters show."""
        child = self.python("""
import threading
os.sched_setaffinity(0, {int(sys.argv[1])})
def work():
    while True:
        end = time.thread_time() + 0.002
        while time.thread_time() < end: pass
        time.sleep(0.001)
for _ in range(8): threading.Thread(target=work, daemon=True).start()
os.write(1, b"0")
time.sleep(60)
""", max(self.cpus))
        times, scans = host.psutil.cpu_times(), 0
        steal = lambda: times._replace(steal=times.steal + scans * 0.0183)
        # Only the other processes of this shared host are left out.
        with (patch.object(os, "cpu_count", return_value=1), patch.object(host.psutil, "cpu_times", steal),
              patch.object(host.Outside, "read", lambda outside, _: outside.readings.append((0, 0))),
              host.Waits(child.pid, 5) as waits):
            waits.cpus = {max(self.cpus)}  # As if the runner had left it only this one, on a host with no other.
            for scans in range(1, 51):
                time.sleep(host.SCAN_S)
                waits.scan()
                if scans % 10 == 0:
                    waits.judge()
        self.assertGreater(max(waits.wait_ns.values()), 5e6 * host.MAX_WAIT_MS)
        self.assertEqual(waits.take(), dict(wait_ms=0))

    def outside(self, script, *args, ours=False):
        """Return the CPU s that a process says it used in a second, and what the capture's monitor saw outside."""
        child = self.python("""
import struct
def spin(seconds):
    end = time.process_time() + seconds
    while time.process_time() < end: pass
def spent():
    return sum(os.times()[:4])
os.write(1, b"0")
os.read(0, 1)
before, end = spent(), time.monotonic() + 1
while time.monotonic() < end:
""" + script + """
os.write(1, struct.pack("d", spent() - before))
os.read(0, 1)
""", *args)
        others = {int(pid) for pid in os.listdir("/proc") if pid.isdigit()} - {child.pid}
        listed = os.listdir

        def listdir(path):
            """Hide what else runs on this host, but not what the child started."""
            return [name for name in listed(path) if path != "/proc" or not name.isdigit() or int(name) not in others
                    and self.descends(int(name), child.pid)]
        idle = self.python("os.write(1, b'0'); time.sleep(60)")
        with (patch.object(os, "listdir", listdir), patch.object(os, "cpu_count", return_value=1),
              host.Waits(child.pid if ours else idle.pid, 5) as waits):
            before = waits.outside.ran_ns
            child.stdin.write(b"1")
            while not select.select([child.stdout], [], [], host.SCAN_S)[0]:
                waits.scan()
            waits.scan()
            spent, = struct.unpack("d", child.stdout.read(8))
            return spent, (waits.outside.ran_ns - before) / 1e9

    @staticmethod
    def descends(pid, ancestor):
        try:
            while pid > 1 and pid != ancestor:
                pid = int(host.after_name(Path(f"/proc/{pid}/stat").read_bytes())[1])
        except (FileNotFoundError, ProcessLookupError):
            return False
        return pid == ancestor

    def test_outside_cpu(self):
        steady, children = "    spin(0.01)", """
    if not (pid := os.fork()):
        spin(0.012)
        os._exit(0)
    os.waitpid(pid, 0)"""
        for name, script in dict(steady=steady, children=children).items():
            with self.subTest(name):
                spent, seen = self.outside(script)
                self.assertGreater(spent, 0.3)
                self.assertAlmostEqual(seen, spent, delta=0.1 * spent + 0.04)
            with self.subTest(name, ours=True):
                self.assertEqual(self.outside(script, ours=True)[1], 0)

    def test_other_users_count(self):
        """Root's processes have clocks that anyone can read."""
        if Path("/proc/1").stat().st_uid == os.getuid():
            self.skipTest("requires another user's process")
        self.assertGreater(host.cpu_ns(1), 0)
        outside = host.Outside()
        outside.read([])
        self.assertIn(1, outside.clocks)

    def test_starved_by_other_processes(self):
        """One long process outside starves a capture, and so do many that each live for a few ms."""
        core = min(self.cpus)
        if len(self.cpus) == 1:
            self.skipTest("requires a second core")
        os.sched_setaffinity(0, self.cpus - {core})
        pin = "os.sched_setaffinity(0, {int(sys.argv[1])}); os.write(1, b'0')\nwhile True:"
        for name, work in dict(long=" pass", short="""
    if not (pid := os.fork()):
        end = time.process_time() + 0.006
        while time.process_time() < end: pass
        os._exit(0)
    os.waitpid(pid, 0)
""").items():
            with self.subTest(name):
                others = [self.python(pin + work, core) for _ in range(2)]
                child, worst = self.python(pin + " pass", core), dict(wait_ms=0)
                with patch.object(os, "cpu_count", return_value=1), host.Waits(child.pid, 5) as waits:
                    waits.cpus = {core}  # As if the runner had left it only this one, on a host with no other.
                    end = time.monotonic() + 10
                    while worst["wait_ms"] <= host.MAX_WAIT_MS and time.monotonic() < end:
                        for _ in range(10):
                            time.sleep(host.SCAN_S)
                            waits.scan()
                        waits.judge()
                        worst = waits.take()
                self.assertGreater(worst["wait_ms"], host.MAX_WAIT_MS)
                # The void explains itself.
                self.assertGreaterEqual(sum(worst["waits_ms"]) + 0.1, worst["wait_ms"])
                self.assertTrue(worst["name"].startswith("python"))
                self.assertGreaterEqual(worst["outside_cpu_ms"], worst["wait_ms"])
                self.assertIn("steal_ms", worst)
                for process in (*others, child):
                    process.kill()
                    process.wait()

    def test_short_lives_count(self):
        """The capture's CPU includes threads and processes that came and went between two scans."""
        child = self.python("""
import struct, threading, warnings
warnings.simplefilter("ignore")  # Python warns of forking next to threads.
def work():
    end = time.thread_time() + 0.004
    while time.thread_time() < end: pass
def spent():
    return sum(os.times()[:4])
os.write(1, b"0")
os.read(0, 1)
before, end = spent(), time.monotonic() + 1
while time.monotonic() < end:
    if not (pid := os.fork()):
        work()
        os._exit(0)
    os.waitpid(pid, 0)
    thread = threading.Thread(target=work)
    thread.start()
    thread.join()
os.write(1, struct.pack("d", spent() - before))
os.read(0, 1)
""")
        with host.Waits(child.pid, 5) as waits:
            before = waits.tree_ns
            child.stdin.write(b"1")
            while not select.select([child.stdout], [], [], host.SCAN_S)[0]:
                waits.scan()
            waits.scan()
            spent, = struct.unpack("d", child.stdout.read(8))
            seen = (waits.tree_ns - before) / 1e9
        self.assertGreater(spent, 0.5)
        # Each of the four times that make up `spent` is only good to a clock tick, before and after.
        self.assertAlmostEqual(seen, spent, delta=8 * host.TICK_NS / 1e9)

    def test_wait_after_a_sleep(self):
        """The monitor counts at least what a thread that times its own waits saw."""
        core = min(self.cpus)
        self.hog(core)
        # Low priority, so that the other process holds it up for long.
        child = self.python("""
import struct
os.sched_setaffinity(0, {int(sys.argv[1])}); os.nice(19); os.write(1, b"0")
while os.read(0, 1):
    began = time.monotonic() + 0.03
    time.sleep(0.03)
    ran = time.thread_time()
    while time.thread_time() < ran + 0.005: pass
    os.write(1, struct.pack("d", time.monotonic() - began - (time.thread_time() - ran)))
""", core)
        real = []
        with host.Waits(child.pid, 5) as waits:
            while len(real) < 3:
                while not self.asleep(child):  # Until it waits for its cue.
                    pass
                waits.scan()
                counted = -waits.wait_ns.get(child.pid, 0)
                child.stdin.write(b"1")
                while not select.select([child.stdout], [], [], host.SCAN_S)[0]:
                    waits.scan()
                waits.scan()
                counted += waits.wait_ns[child.pid]
                real += struct.unpack("d", child.stdout.read(8))
                self.assertGreater(counted / 1e9, real[-1] - 0.001)
        self.assertGreater(1000 * max(real), host.MAX_WAIT_MS)

    def test_exit_while_listed(self):
        """The capture lives on when one of its processes exits between two steps of a scan."""
        for step in ("listdir", "open", "pread"):
            with self.subTest(step=step):
                child = self.python("os.write(1, b'0'); time.sleep(60)")
                original = getattr(os, step)

                def exits(path, *args, **kwargs):
                    if child.returncode is None and path != "/proc":
                        # The kernel has found the process, but not yet what was asked of it.
                        if step == "listdir":
                            found = os.open(os.path.dirname(path), os.O_RDONLY)
                            self.addCleanup(os.close, found)
                        child.kill()
                        child.wait()
                        if step == "listdir":
                            return os.open("task", os.O_RDONLY, dir_fd=found)
                    return original(path, *args, **kwargs)
                waits = host.Waits(child.pid, 5)
                with patch.object(os, step, exits), waits:
                    self.assertIsNotNone(child.returncode)
                    waits.walk()
                    self.assertEqual(waits.threads, {})
                    waits.scan()
                    waits.judge()
                    host.sample(waits)

    def test_file_limit(self):
        """Adapters start with the limit they always had, even next to another capture."""
        limit = lambda: resource.getrlimit(resource.RLIMIT_NOFILE)[0]
        before, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
        self.addCleanup(resource.setrlimit, resource.RLIMIT_NOFILE, (before, hard))
        resource.setrlimit(resource.RLIMIT_NOFILE, (1024, hard))
        first, second = host.Waits(os.getpid(), 5), host.Waits(os.getpid(), 5)
        with second:
            with first:
                raised = limit()
            self.assertEqual(limit(), raised)
        self.assertGreater(raised, 1024)
        self.assertEqual(limit(), 1024)

    def test_scans_keep_pace(self):
        """Slow work between scans must not add to the 10 ms between them."""
        now, scans, rows = 0, [], []

        def spend(seconds):
            nonlocal now
            now += seconds

        def scan(_, threads=None):
            scans.append(now)
            spend(0.007 if threads is None else 0.003)  # A full scan also walks the tree.

        def sample(_):
            rows.append(now)
            spend(0.015)
            return dict(time_ns=round(rows[-1] * 1e9), cpu_s=0, idle_s=len(rows), steal_s=0, used_bytes=0, max_wait=dict(wait_ms=0))
        capture = Mock(returncode=None, pid=os.getpid())
        capture.poll.side_effect = lambda: setattr(capture, "returncode", 0 if now > 3 else None)
        with (patch.object(host, "time", Mock(monotonic=lambda: now, sleep=spend, monotonic_ns=lambda: 0, process_time_ns=lambda: 0)),
              patch.object(host.Waits, "scan", scan),
              patch.object(host.Waits, "judge", lambda _: None)):
            host.monitor(capture, self.log, 5, sample)
        gaps = [after - before for before, after in zip(scans[1:], scans[2:])]
        self.assertLess(max(gaps), 0.0181)  # One scan and sample in a row.
        self.assertLess(sorted(gaps)[len(gaps) * 9 // 10], 0.0101)
        # A thread whose waits the kernel made up is read more often in between.
        waits = host.Waits(os.getpid(), 5)
        waits.watched, now, scans[:] = {1: None}, 0, []
        with (patch.object(host, "time", Mock(monotonic=lambda: now, sleep=spend)),
              patch.object(waits, "scan", lambda threads: scans.append((now, threads)))):
            waits.sleep(0.0099)
        self.assertEqual([round(at, 4) for at, _ in scans], [0.0025, 0.005, 0.0075])
        self.assertTrue(all(threads is waits.watched for _, threads in scans))
        # Each full row spans the second that the idle rule needs.
        self.assertTrue(all(1 <= after - before < 1.05 for before, after in zip(rows, rows[1:-1])))

    def scan(self, *windows, outside_ms=(6400,) * 4, host_ms=0):
        """Feed one thread's cumulative (CPU, wait) in ms through 100 ms windows of a 64-core host."""
        def read(outside, _):
            outside.ran_ns = sum(outside_ms[:scans]) * 10**6
            outside.readings.append((scans * 10**8, outside.ran_ns))
        # This process stands for a live thread nobody restricted.
        thread = host.Thread(os.getpid(), os.getpid())
        thread.stat, thread.read_ns = b"1 (a (b) c) R", 0
        updates = (thread.update(i * 10**8, False, i * 10**8, *(ms * 10**6 for ms in window)) if window else 0
                   for i, window in enumerate([None, *windows]))

        def clock(waits):
            # What the host shows beyond the capture is steal, or rounding.
            return scans * 10**8, waits.tree_ns, waits.tree_ns + scans * host_ms * 10**6, scans * host_ms * 10**6

        def walk(waits):
            found = {} if waits.threads else {thread.tid: thread}
            waits.threads.update(found)
            return found
        scans = 0
        with (patch.object(host.Waits, "_clock", clock), patch.object(os, "cpu_count", return_value=64),
              patch.object(host.Outside, "read", read),
              patch.object(host.Waits, "walk", walk),
              patch.object(host.Waits, "count", lambda waits: setattr(waits, "tree_ns", thread.ran)),
              patch.object(thread, "scan", lambda: next(updates)),
              patch.object(os, "sched_getaffinity", return_value=set(range(64)))):
            peaks = []
            with host.Waits(1, 5) as waits:
                for scans in range(1, len(windows) + 1):
                    waits.scan()
                    waits.judge()
                    peaks.append(waits.take()["wait_ms"])
        return peaks

    def test_attribution(self):
        # A quiet capture's waits stay as they are, and each window counts alone.
        self.assertEqual(self.scan((10, 3), (20, 17), (30, 42)), [3, 14, 25])
        # A scan can miss a thread. A smaller reading is a new thread with a reused ID.
        self.assertEqual(self.scan((10, 50), None, (20, 51), (1, 2)), [50, 0, 1, 2])
        # Others ran for 10 ms in all, so they explain no more than that of a 30 ms wait.
        self.assertEqual(self.scan((40, 0), (80, 30), outside_ms=(5, 5)), [0, 10])
        # Nor does steal, which a hypervisor can make up.
        self.assertEqual(self.scan((40, 0), (80, 30), outside_ms=(0, 0), host_ms=1830), [0, 0])
        # Others filled the host in the window where the wait began, then stopped.
        self.assertEqual(self.scan((10, 0), (20, 50), outside_ms=(6400, 10)), [0, 50])
        # The capture filled the host by itself.
        self.assertEqual(self.scan((6100, 30)), [0])
        with patch.object(os, "getpriority", side_effect=[0, 10]):
            self.assertEqual(self.scan((10, 30)), [0])

    def longest(self, *readings, absent_ns=None, outside_ms=None):
        """Feed one thread's (asleep, cumulative wait in ms) through scans 10 ms apart.

        Other work fills the host, or runs for `outside_ms` before each scan.
        """
        thread, waits = host.Thread(os.getpid(), os.getpid(), absent_ns), host.Waits(os.getpid(), 5)
        self.addCleanup(thread.close)
        waits.outside = waits.outside or host.Outside()
        ran = [0, *(outside_ms or [10**6] * len(readings))]
        with patch.object(waits.outside, "read"):
            waits.outside.readings.append((0, 0))
            for i, (asleep, waited) in enumerate(readings, 1):
                waits.outside.ran_ns = sum(ran[:i + 1]) * 10**6
                waits.outside.readings.append((i * 10**7, waits.outside.ran_ns))
                if (wait := thread.update(i * 10**7, asleep, i * 10**7, 0, waited * 10**6)):
                    waits.note(thread, wait)
                waits.settle()
        return waits.longest.get(thread.tid, (0,))[0] / 1e6

    def test_each_wait_needs_its_own_cause(self):
        asleep, ready = True, False
        # Ten waits of 3 ms each, of a thread that also sleeps in between.
        burst = [(asleep, 3 * i) for i in range(11)]
        self.assertEqual(self.longest(*burst), 30)
        # Other work before or after a wait did not cause it, however much there was.
        self.assertEqual(self.longest(*burst, outside_ms=[500] + [0] * 10), 0)
        self.assertEqual(self.longest(*burst, outside_ms=[0, 0, 500] + [0] * 8), 3)
        self.assertEqual(self.longest(*burst, outside_ms=[0] + [2] * 10), 20)
        # A thread never seen asleep may have begun each wait before the last scan, but nothing counts twice.
        self.assertEqual(self.longest(*[(ready, 3 * i) for i in range(11)], outside_ms=[0] + [1] * 10), 10)
        # One long wait shows only once it is over. All that ran since it began can have caused it.
        self.assertEqual(self.longest((asleep, 0), *[(ready, 0)] * 4, (ready, 45), outside_ms=[0] + [9] * 5), 45)
        self.assertEqual(self.longest((asleep, 0), *[(ready, 0)] * 4, (ready, 45), outside_ms=[0, 9, 0, 0, 0, 0]), 9)

    def test_suspect_waits(self):
        thread = host.Thread(os.getpid(), os.getpid())
        self.addCleanup(thread.close)
        thread.update(10**7, True, 10**7, 0, 0)
        thread.update(2 * 10**7, True, 2 * 10**7, 0, 10**6)
        self.assertIsNone(thread.suspect_ns)
        # A whole sleep between two scans, booked as a wait.
        thread.update(3 * 10**7, True, 3 * 10**7, 0, 10 * 10**6)
        self.assertEqual(thread.suspect_ns, 3 * 10**7)

    def test_only_waits_count(self):
        asleep, ready = True, False
        # The kernel booked 45 ms, but the thread slept until at least the last scan.
        self.assertEqual(self.longest(*[(asleep, 0)] * 4, (ready, 45)), 10)
        # It woke early in the wait, and has been ready since.
        self.assertEqual(self.longest((asleep, 0), *[(ready, 0)] * 3, (ready, 45)), 40)
        # Never seen asleep, so all of it may be real.
        self.assertEqual(self.longest(*[(ready, 0)] * 4, (ready, 45)), 45)
        # The last scan found no such thread, so no more than the time since can be real.
        self.assertEqual(self.longest((ready, 45), absent_ns=0), 10)
        self.assertEqual(self.longest((asleep, 45), absent_ns=0), 10)
        # It started right after that scan, and has been ready since.
        self.assertEqual(self.longest(*[(ready, 0)] * 3, (ready, 39), absent_ns=0), 39)
        # Seen asleep only after the wait ended.
        self.assertEqual(self.longest(*[(ready, 0)] * 4, (asleep, 45)), 45)
        # A move between cores books a wait in parts.
        self.assertEqual(self.longest((asleep, 0), (ready, 0), (ready, 12), (ready, 12), (ready, 24)), 24)
        # The parts count together wherever they fall, but not once 100 ms have passed.
        self.assertEqual(self.longest(*[(ready, 0)] * 8, (ready, 12), (ready, 12), (ready, 24)), 24)
        self.assertEqual(self.longest((ready, 12), *[(ready, 12)] * 9, (ready, 24)), 12)


class FlowEvidence(unittest.TestCase):
    @on_linux
    def test_browser_upload_is_excluded_before_queueing(self):
        in_netns("-c", """
import socket, struct
from runner import netns, flows, wire, transport
wire.PhaseSupervisor(transport.LINKS)
with socket.socket(socket.AF_PACKET, socket.SOCK_DGRAM, socket.htons(3)) as tap:
    flows.exclude_page_socket(tap, 8000)
    def post(port):
        with socket.socket() as server, socket.socket() as client:
            server.bind(("127.0.0.1", port))
            server.listen()
            client.connect(server.getsockname())
            with server.accept()[0] as other:
                for sender, receiver in [(client, other), (other, client)]:
                    sender.sendall(b"post")
                    assert receiver.recv(4) == b"post"
    post(8000)
    assert struct.unpack("=II", tap.getsockopt(263, 6, 8)) == (0, 0)
    post(8001)
    assert struct.unpack("=II", tap.getsockopt(263, 6, 8))[0] > 0
""")

    def test_tcp_requires_the_same_established_tuple_in_both_namespaces(self):
        flow = dict(PAIR, interface="veth-c", protocol="tcp", up=20, down=10, established=True)
        for name in ("websocket", "websocket-tcp", "hls-tcp", "ll-hls-tcp"):
            self.assertEqual(flows.media_flows([flow], name, "veth-c"), [flow])
        for bad in (dict(protocol="udp"), dict(interface="lo"), dict(local="10.231.0.3:1"),
                    dict(remote="127.0.0.1:1"), dict(up=0), dict(down=True), dict(established=1)):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                flows.media_flows([flow | bad], "websocket", "veth-c")

    def test_tcp_playback_hop_requires_runner_tuple_and_ports(self):
        row = replace(ROWS["moq-js-relay"], transport="hls-tcp", topology="playback-relay")
        flow = dict(local="10.231.0.1:4567", remote="10.231.0.2:4444", protocol="tcp", established=True)
        transport.verify_tcp_hop(row, dict(local=flow["local"], remote=flow["remote"]), flow)
        for bad in ({**flow, "local": "10.231.0.1"}, {**flow, "remote": "10.231.0.3:4444"},
                    {**flow, "established": False}, {**flow, "protocol": "udp"}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                transport.verify_tcp_hop(row, {"local": bad["local"], "remote": bad["remote"]}, bad)

    @on_linux
    def test_raw_udp_peers_and_namespace_isolation(self):
        """No connect(), adapter or socket table. Even an extra local send must invalidate the capture."""
        rows = json.loads(in_netns("-c", """
import json, os, socket
from runner import netns, flows, wire, transport
supervisor = wire.PhaseSupervisor(transport.LINKS)
observer = supervisor.observer("quic")
def udp(ip):
    sock = socket.socket(type=socket.SOCK_DGRAM)
    sock.bind((ip, 0))
    return sock
def exchange(caller, peer):
    caller.sendto(b"hello", peer.getsockname())
    message, addr = peer.recvfrom(10)
    peer.sendto(message, addr)
    assert caller.recvfrom(10) == (b"hello", peer.getsockname())
with open("/proc/thread-self/ns/net") as here, open("/run/netns/peer") as there:
    os.setns(there.fileno(), os.CLONE_NEWNET)
    peer, relay = udp(netns.PEER_IP), udp("127.0.0.1")
    os.setns(here.fileno(), os.CLONE_NEWNET)
caller, loopback = udp(netns.IMPAIRED_IP), udp("127.0.0.1")
with observer.observe():
    try:
        socket.getaddrinfo("no-resolver.invalid", 443)
    except socket.gaierror:
        pass  # A lookup must fail locally without sending a loopback DNS packet.
    else:
        raise AssertionError("unexpected DNS resolution")
    exchange(relay, relay)
    exchange(caller, peer)
rows = [observer.evidence(), [caller.getsockname(), peer.getsockname()]]
for transport, target in (("quic", loopback), ("websocket", peer)):
    observer = supervisor.observer(transport)
    try:
        with observer.observe():
            exchange(caller, peer)
            if target is loopback:
                exchange(loopback, loopback)
    except ValueError as error:
        rows.append(str(error))
print(json.dumps(rows))
"""))
        observed_flows, sockets, bypass, fallback = rows
        self.assertEqual(flows.flow_pair(observed_flows[0]), dict(zip(("local", "remote"), ("%s:%d" % tuple(s) for s in sockets))))
        self.assertEqual(flows.media_flows(observed_flows, "quic", "veth-a"), observed_flows)
        self.assertEqual(observed_flows[0]["up"], 14 + 20 + 8 + len(b"hello"))
        self.assertIn("off-veth udp on lo", bypass)
        self.assertIn("unexpected media protocol", fallback)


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

        with (patch.object(wire, "check_support"), patch.object(wire, "setup"),
              patch.object(wire, "process", side_effect=[nullcontext(peer), nullcontext(local)]),
              patch.object(wire, "now", lambda: clock), patch.object(wire.time, "sleep", advance)):
            capture = wire.PhaseSupervisor(transport.LINKS)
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
            self.simulate(math.inf, 60, budget=2 * wire.BIND_MS)
        with self.assertRaisesRegex(TimeoutError, "profile deadline"):
            self.simulate(10, math.inf, budget=2 * wire.BIND_MS)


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
        actual = {name: self.sent(network.LINKS, tomllib.loads(VoiceCell(next(iter(VOICE_ROWS)), name).profile_text(3)), flat)
                  for name in voice_profiles()}
        self.assertEqual(actual, expected["voice"])

    def test_staged_av_epoch_reaches_capture_supervisor_environment(self):
        with patch.dict(os.environ, {"BENCH_AV_EPOCH": "2"}):
            self.assertEqual(supervisor.runtime_env()["BENCH_AV_EPOCH"], "2")

    def test_bad_packet_queues(self):
        rate = dict(bits_per_second=1_000_000, burst=1500, queue="500ms")
        # A queue too short for the burst still holds it.
        self.assertIn("limit 3 ", " ".join(map(str, netns.packet_queue(dict(delay="1ms", rate={**rate, "burst": 2401, "queue": "1ms"})))))
        for config, bits_per_second in ((dict(rate={**rate, "burst": 0}), None), (dict(rate={**rate, "burst": 1.5}), None),
                                        (dict(rate={**rate, "queue": 500}), None), (dict(rate={**rate, "bits_per_second": -1}), None),
                                        (dict(rate=rate), -1), ({}, 1_000_000), (dict(batch=dict(count=0, window="20ms")), None), (dict(loss=2), None)):
            with self.subTest(config=config, bits_per_second=bits_per_second), self.assertRaises(ValueError):
                netns.packet_queue(dict(delay="1ms", **config), bits_per_second)


class Stamped(Folder):
    def inputs(self, durations=(40, 60), clip="sintel"):
        return stamped.av_inputs(self.root, "stamp", durations, clip)

    def stamp(self, command, check):
        if command[0] == "sync":
            return
        self.assertEqual(command[2], "--durations")
        for seconds in command[3:command.index("--clip")]:
            source = command[1] / seconds
            source.mkdir(parents=True)
            for name in ("video.y4m", "audio.wav"):
                (source / name).write_text(seconds + name)

    def test_verified_av_cache_hit_and_invalidation(self):
        with patch.object(stamped.subprocess, "run", side_effect=self.stamp) as build:
            with self.inputs() as entry:
                self.assertEqual({path.name for path in entry.iterdir()}, {"40", "60"})
                for cached in sorted(path for path in (self.root / "stamped").iterdir()
                                     if (path / "manifest.json").is_file()):
                    manifest = json.loads((cached / "manifest.json").read_text())
                    self.assertEqual(set(manifest["files"]), {"video.y4m", "audio.wav"})
                    for name, digest in manifest["files"].items():
                        self.assertEqual(digest, hashlib.sha256((cached / name).read_bytes()).hexdigest())
                        self.assertEqual((cached / name).stat().st_mode & 0o777, 0o444)
                original_60 = next(path for path in (self.root / "stamped").iterdir()
                                   if (path / "manifest.json").is_file()
                                   if (path / "video.y4m").read_text() == "60video.y4m")
            with self.inputs((60, 40, 60)) as hit:
                original_40 = (hit / "40").resolve()
                self.assertTrue(original_40.is_dir())
            self.assertEqual(build.call_count, 4)
            with self.inputs((40,)) as shorter:
                self.assertEqual((shorter / "40" / "video.y4m").read_text(), "40video.y4m")
            with patch.dict(stamped.stamp.CLIPS, sintel=("new", "pin")), self.inputs() as other:
                self.assertNotEqual((other / "40").resolve(), original_40)
            with self.inputs(clip="tears-of-steel") as other:
                self.assertNotEqual((other / "40").resolve(), original_40)
            file = original_60 / "video.y4m"
            file.chmod(0o644)
            file.write_bytes(b"x" * file.stat().st_size)
            file.chmod(0o444)
            with self.assertRaisesRegex(ValueError, "SHA-256"), self.inputs():
                self.fail("accepted tampered stamped input")
            self.assertFalse(entry.exists())
            with self.inputs() as repaired:
                self.assertEqual((repaired / "60/video.y4m").read_text(), "60video.y4m")

    def test_capture_tampering_evicts_all_durations(self):
        evidence = self.root / "evidence"
        evidence.mkdir()
        (evidence / "profile.toml").touch()
        with patch.object(stamped.subprocess, "run", self.stamp), self.inputs():
            pass
        cached = {
            seconds: next(path for path in (self.root / "stamped").iterdir()
                          if (path / "manifest.json").is_file()
                          if (path / "video.y4m").read_text() == f"{seconds}video.y4m")
            for seconds in (40, 60)
        }
        with self.assertRaisesRegex(ValueError, "changed the stamped reference"), self.inputs() as entry:
            def change(*args):
                (entry / "60/audio.wav").unlink()
                raise host.ContendedHost("busy")

            with patch.object(supervisor, "monitor", change):
                supervisor.launch([sys.executable, "-c", ""], entry, evidence, 5)
        self.assertFalse(cached[60].exists())
        self.assertFalse(cached[40].exists())

    def test_stale_assembled_inputs_are_removed(self):
        stamped_root = self.root / "stamped"
        stale = stamped_root / ".assembled-stale"
        stale.mkdir(parents=True)
        (stale / "video.y4m").write_text("orphan")
        with patch.object(stamped.subprocess, "run", self.stamp), self.inputs() as entry:
            self.assertTrue(entry.is_dir())
        self.assertFalse(stale.exists())


class Launch(Folder):
    """Every capture of either suite runs through one launch, which refuses a changed input."""

    def test_compiler_trap_is_independent_of_host_tmpdir(self):
        # Simulate the mount over the host runtime directory during namespace setup.
        host_tmp = self.root / "host-tmp"
        host_tmp.mkdir()
        with (patch.object(tempfile, "tempdir", str(host_tmp)),
              self.assertRaisesRegex(RuntimeError, "go ran during a capture"),
              supervisor.clean_env(self.root / "role") as env):
            host_tmp.rename(self.root / "hidden")
            subprocess.run(["go", "version"], env=env, check=False)

    def test_compiler_trap_reports_missing_runtime(self):
        with patch.object(supervisor.shutil, "which", return_value=None), \
             self.assertRaisesRegex(RuntimeError, "cannot find runtime bun"), \
             supervisor.clean_env(self.root / "role", runtimes=("bun",)):
            pass

    def test_early_child_exit_is_reported_as_called_process_error(self):
        source, evidence = self.root / "source", self.root / "evidence"
        source.mkdir()
        evidence.mkdir()
        (evidence / "profile.toml").touch()
        command = [sys.executable, "-c", "import os; os._exit(7)"]
        with self.assertRaises(subprocess.CalledProcessError) as failure:
            supervisor.launch(command, source, evidence, 0, config={"payload": "x" * 131072})
        self.assertEqual(failure.exception.returncode, 7)

    def test_capture_outputs_reject_symlinks(self):
        output = self.root / "output"
        saved = self.root / "saved"
        saved.write_text("capture")
        output.symlink_to(saved)
        with self.assertRaisesRegex(ValueError, "symlinked"):
            transport.move_regular(output, self.root / "moved", "video.y4m")

    def test_failed_capture_preserves_adapter_error_when_evidence_exists(self):
        source, work = self.root / "source", self.root / "work"
        source.mkdir()
        work.mkdir()

        def failed(*args, **kwargs):
            evidence = Path(kwargs["config"]["work"], "evidence")
            evidence.mkdir()
            (evidence / "adapter.log").write_text("adapter started")
            raise RuntimeError("adapter primary error")

        cell = Cell("webrtc-chrome-p2p", "livetok-parity", "low-bw", "sender")
        with patch.object(transport, "launch", failed), self.assertRaisesRegex(RuntimeError, "adapter primary error"):
            transport.capture(cell, 1, source, work)

    def test_relay_log_survives_a_killed_adapter_without_keep_failed(self):
        source, evidence = self.root / "source", self.root / "evidence"
        source.mkdir()
        evidence.mkdir()
        relay = self.root / "peer/relay.log"
        relay.parent.mkdir()
        (evidence / "profile.toml").touch()
        command = [sys.executable, "-c", """
import os, signal, sys
from pathlib import Path
Path(sys.argv[1]).write_bytes(b"relay after bind\\n")
os.kill(os.getpid(), signal.SIGKILL)
""", relay]
        stderr = io.BytesIO()
        with (patch.object(sys, "stderr", Mock(buffer=stderr)),
              self.assertRaises(subprocess.CalledProcessError) as failure):
            supervisor.launch(command, source, evidence, 0, relay=relay)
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
        executable.with_name("fixture.json").write_text(json.dumps(bend))
        self.log = work / "evidence/stderr.log"
        with (patch.object(transport, "ROOT", root),
              # Fixture runs publish no scores, so they do not need an idle host.
              patch.dict(POLICY, warmup_s=0.1, duration_s={cell.scenario: scored_s}, min_idle_pct=0), patch.object(host, "MAX_WAIT_MS", math.inf),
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
            (graded / "comparison.mp4").write_bytes(b"test-only")
            scores = report()
            scores["video"]["resolution_histogram"] = {}
            (graded / "report.json").write_text(json.dumps(scores))
            with (graded / "timeline.jsonl").open("w") as stream:
                for index, frame in enumerate(self.timestamps["video"]):
                    at = frame["capture_ms"] - self.timestamps["origin_ms"]
                    print(json.dumps(dict(frame, capture_index=index, phase="warmup", frame_id=index,
                                          capture_ms=at, fresh=True, latency_ms=at - index * 1000 / 30,
                                          lip_sync_ms=None)), file=stream)
            (work / "evidence/host.jsonl").write_text(host_log())
            jobs = [(cell, 2)]
            # Recheck the network using the fixture's abbreviated capture clock.
            with patch.object(transport, "POLICY", dict(warmup_s=0.1, duration_s={cell.scenario: 0.1})):
                hashes = runner.accept(cell, 2, work, graded, diagnostic=True)
                diagnostic.save(graded, cell, 2, hashes)
                self.assertEqual(list(diagnostic.pending(jobs, runner.recheck)), [])
                path = diagnostic.output / cell.path / "2"
                for log in (host_log(idle=0), host_log(wait=host.MAX_WAIT_MS + 1)):
                    (path / "host.jsonl").write_text(log)
                    (path / ".verified.json").write_text(json.dumps(diagnostic.receipt(bundle.fingerprint(path))))
                    self.assertEqual(list(diagnostic.pending(jobs, runner.recheck)), jobs)
                (path / "host.jsonl").write_text(host_log())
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

    def test_adapter_boundary(self):
        ambient = dict.fromkeys(("MOQ_TEST", "HTTP_PROXY", "NODE_OPTIONS", "RUST_LOG", "GOMAXPROCS",
                                 "TOKIO_WORKER_THREADS", "SSLKEYLOGFILE", "AV_FIXTURE", "UNDECLARED"), "ambient")
        for cell in (SENDER, RECEIVER):
            with self.subTest(cell=cell), patch.dict(os.environ, ambient):
                self.capture(cell, inspect=True)
                work = self.log.parent.parent
                scratch = set()
                for role in ("peer", "impaired"):
                    own = work / role
                    seen = json.loads((own / "seen.json").read_text())
                    self.assertEqual(seen["pid1"][1:], ["-m", "runner.transport"])
                    self.assertEqual(seen["stdin"], "")
                    env = seen["env"]
                    self.assertFalse(ambient.keys() & env.keys())
                    self.assertEqual([env[key] for key in ("TZ", "LC_ALL", "NO_COLOR")], ["UTC", "C.UTF-8", "1"])
                    # Nix's Python wrapper spells PYTHONNOUSERSITE=1 as "true".
                    self.assertEqual(seen["no_user_site"], 1)
                    self.assertEqual(env["HOME"], env["TMPDIR"])
                    self.assertEqual(env["HOME"], env["XDG_RUNTIME_DIR"])
                    scratch.add(env["HOME"])
                    for value in ("profile.toml", "host.jsonl", "wire_series.jsonl", "impairment.json",
                                  "stderr.log", "warmup_s", "scored_s", cell.scenario):
                        self.assertNotIn(value, json.dumps(seen))
                    self.assertNotIn("0.1", seen["argv"])
                    files = list(map(Path, seen["files"]))
                    self.assertEqual([file for file in files if file.name == "manifest.json"], [own / "manifest.json"])
                    for flag in ("--manifest-out", "--output-video", "--output-audio", "--timestamps-out"):
                        if flag in seen["argv"]:
                            self.assertEqual(Path(seen["argv"][seen["argv"].index(flag) + 1]).parent, own)
                self.assertEqual(len(scratch), 2)

    def test_ignored_compilers_void_either_role(self):
        for role in ("peer", "impaired"):
            with self.subTest(role=role), self.assertRaises(RuntimeError) as failure:
                self.capture(compile=role)
            self.assertEqual(str(failure.exception).splitlines(),
                             [f"{tool} ran during a capture" for tool in ("go", "cc", "esbuild", "esbuild")])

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
from runner import netns, flows, wire, transport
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
from runner import netns, flows, wire, transport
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
            profile = f'name = "pair"\nshared = true\nseed = 1\n[up]\n{step}\n[down]\n{step}\n'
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

            observer = Mock(environment={}, evidence=lambda: [], observe=nullcontext)
            with (patch.object(wire.PhaseSupervisor, "observer", return_value=observer),
                  patch.object(transport, "LINKS", links), patch.object(transport, "now", return_value=0) as now,
                  patch.object(wire, "now", now),
                  patch.object(transport, "read_origin", return_value=0), patch.object(wire, "watch", watch),
                  patch.object(wire, "check_support"), patch.object(wire, "setup"), patch.object(netns, "impair"),
                  patch.object(wire, "process", side_effect=[nullcontext(Mock(pid=2)), nullcontext(Mock(pid=3))])):
                transport.supervise("fixture", "sender", 0, 1, work, work, work, work / "evidence",
                                    profile, {"impaired": {}, "peer": {}}, SENDER.adapter)
            report = json.loads((work / "evidence/impairment.json").read_text())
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
