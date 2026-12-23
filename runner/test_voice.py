"""Voice runner integrity tests with real, unscored socket endpoints."""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from .voice import run
from .voice.bundle import clean, index
from .voice.contract import VoiceAdapter, merge_roles, verify_adapter
from .voice.impairment import verify_impairment
from .voice.matrix import VOICE_SEEDS, VoiceCell, voice_matrix
from grader.voice.model import ASR_MODEL_SHA256
from grader.voice.normalize import TEXT_NORMALIZER_VERSION
from grader.voice.report import SCHEMA_VERSION

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "voice"


def good_report():
    paired = dict(speech_coverage_pct=100, audio_coverage_pct=100, silence_pct=0, underruns=0)
    return dict(suite="voice", schema_version=SCHEMA_VERSION, epoch=1, scenario="clean",
                text_normalizer_version=TEXT_NORMALIZER_VERSION, asr_model_sha256=ASR_MODEL_SHA256,
                uplink=dict(paired, wer=0, entity_accuracy_pct=100),
                downlink=dict(paired, visqol_mos=4))


def fixture_grade(source, work, destination):
    # Exercise the production transport and bundler without ASR or a corpus download.
    caller, agent = [(work / role).read_text() for role in ("caller", "agent")]
    if len({caller, agent, os.readlink("/proc/self/ns/net")}) != 3:
        raise AssertionError("endpoints share a network namespace")
    destination.mkdir(parents=True)
    (destination / "report.json").write_text(json.dumps(good_report()))
    for name in ("voice-timeline.jsonl", "transcript.json", "conversation.wav", "comparison.mp4"):
        (destination / name).write_bytes(b"test-only")


class VoiceRunner(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)

    def test_epoch_profiles_and_seeds(self):
        cells = list(voice_matrix())
        self.assertEqual(VOICE_SEEDS, (1, 2, 3))
        self.assertIn("nat-rebind", {cell.profile for cell in cells})
        self.assertIn("pareto-500-150", {cell.profile for cell in cells})
        for cell in cells:
            self.assertIn("seed = 3", cell.profile_text(3))

    def test_clean_and_publication(self):
        clean(good_report())
        for key, value in (("speech_coverage_pct", 97), ("wer", 0.9), ("entity_accuracy_pct", 45)):
            report = good_report()
            report["uplink"][key] = value
            with self.assertRaises(ValueError):
                clean(report)
        report = good_report()
        report["epoch"] = 2
        with self.assertRaises(ValueError):
            clean(report)
        with self.assertRaisesRegex(ValueError, "incomplete"):
            index(self.root, {})

    @unittest.skipUnless(sys.platform == "linux", "requires Linux namespaces")
    @patch.object(run, "stamp_voice_from_cache", lambda cache, source: source.mkdir())
    @patch.object(run, "executable", lambda name: FIXTURE)
    @patch.object(run, "grade", fixture_grade)
    def test_run_voice_media_paths(self):
        for name in ("ws-opus", "moq-native-direct", "moq-js-direct"):
            with self.subTest(name=name):
                output = self.root / name
                run.run_voice(output, adapter=name, profile="clean")
                self.assertFalse((output / "index.json").exists())
                cell = VoiceCell(name, "clean")
                for seed in VOICE_SEEDS:
                    folder = output / cell.path / str(seed)
                    report = json.loads((folder / "impairment.report.json").read_text())
                    self.assertEqual(report["seed"], seed)
                    self.assertEqual(report["media_bytes"], 4096)
                    self.assertTrue(report["byte_floor"])
                    raw = report["raw"]
                    self.assertEqual(raw["exit_code"], 0)
                    self.assertTrue(raw["endpoint"].startswith("10.231.0.2:"))
                    self.assertEqual(report["backend"], "linux-netem")
                    self.assertEqual(raw["endpoint"], raw["target"])
                    for direction in ("up", "down"):
                        self.assertGreaterEqual(raw["raw"][direction]["qdisc"]["bytes"], 4096)
                    samples = [json.loads(line) for line in (folder / "wire_bytes_series.jsonl").read_text().splitlines()]
                    self.assertGreater(len(samples), 1)
                    for first, second in zip(samples, samples[1:]):
                        self.assertLess(first["timestamp_ms"], second["timestamp_ms"])
                        for key in ("up_bytes", "down_bytes"):
                            self.assertLessEqual(first[key], second[key])
                    for key in ("up_bytes", "down_bytes"):
                        self.assertGreater(samples[-1][key] - samples[0][key], 4096)
                path = folder / "adapter.json"
                for field, bad in (("codec", "pcm16"), ("max_latency_ms", 0), ("media_interface", "veth-fake")):
                    data = json.loads(path.read_text())
                    wrong = self.root / "wrong.json"
                    wrong.write_text(json.dumps({**data, field: bad}))
                    with self.assertRaises(ValueError):
                        verify_adapter(wrong, VoiceAdapter(name, *run.VOICE_ADAPTERS[name]),
                                       mode="sender", max_latency_ms=750, expected_interface="veth-c")

    def test_byte_floor_rebind_and_backend(self):
        path = self.root / "impairment.report.json"
        report = {"backend": "linux-netem", "profile": "nat-rebind", "seed": 2,
                  "veth": {"up_bytes": 250}, "rebinds": 1, "verify": True, "exit_code": 0,
                  "phase_evidence": [{"phase": 0, "counter": 250, "timestamp_ms": 1.0}],
                  "raw": {"up": {"tx_bytes": 250, "qdisc": {"kind": "netem", "bytes": 250}}}}
        def verify(**update):
            path.write_text(json.dumps({**report, **update}))
            return verify_impairment(path, direction="up", encoded_bytes=500, profile="nat-rebind",
                                     seed=2, require_rebind=True)
        self.assertTrue(verify().byte_floor)
        for bad in (dict(veth={"up_bytes": 249}), dict(rebinds=0), dict(exit_code=-15),
                    dict(raw={"up": {"tx_bytes": 500, "qdisc": {"kind": "netem", "bytes": 249}}})):
            with self.assertRaises(ValueError):
                verify(**bad)

    def test_agent_renegotiation_is_rejected(self):
        caller = {
            "mode": "sender", "adapter": "ws-opus", "transport": "websocket",
            "negotiated_codec": "opus", "sample_rate_hz": 48000, "channels": 1,
            "max_latency_ms": 750, "bitrate_bps": 32000,
            "encoder_backend": "fixture-encoder", "decoder_backend": "fixture-decoder",
            "versions": {"fixture": "1.0.0"}, "encoded_bytes": {"up": 100},
        }
        agent = {
            **caller, "mode": "agent", "local": "10.231.0.2:1234",
            "encoded_bytes": {"down": 100}, "renegotiated": True,
        }
        (self.root / "caller.json").write_text(json.dumps(caller))
        (self.root / "agent.json").write_text(json.dumps(agent))
        for role in ("caller", "agent"):
            (self.root / f"{role}.metadata.json").write_text("{}")
        with self.assertRaisesRegex(ValueError, "renegotiation"):
            merge_roles(self.root, "10.231.0.2:1234")

    def test_both_role_assets_are_required(self):
        caller = {
            "mode": "sender", "adapter": "ws-opus", "transport": "websocket",
            "negotiated_codec": "opus", "sample_rate_hz": 48000, "channels": 1,
            "max_latency_ms": 750, "bitrate_bps": 32000,
            "encoder_backend": "fixture-encoder", "decoder_backend": "fixture-decoder",
            "versions": {"fixture": "1.0.0"}, "encoded_bytes": {"up": 100},
        }
        agent = {
            **caller, "mode": "agent", "local": "10.231.0.2:1234",
            "encoded_bytes": {"down": 100},
        }
        (self.root / "caller.json").write_text(json.dumps(caller))
        (self.root / "agent.json").write_text(json.dumps(agent))
        for role in ("caller", "agent"):
            (self.root / f"{role}.metadata.json").write_text(json.dumps({
                "uplink_asset_id": "caller-turn-01", "downlink_asset_id": "downlink-reply-01",
            }))
        merge_roles(self.root, "10.231.0.2:1234")
        for role in ("caller", "agent"):
            metadata = json.loads((self.root / f"{role}.metadata.json").read_text())
            metadata.pop("uplink_asset_id")
            (self.root / f"{role}.metadata.json").write_text(json.dumps(metadata))
            with self.assertRaises(ValueError):
                run._validate_role_assets(self.root)
            metadata["uplink_asset_id"] = "caller-turn-02"
            (self.root / f"{role}.metadata.json").write_text(json.dumps(metadata))
            with self.assertRaises(ValueError):
                run._validate_role_assets(self.root)
            metadata["uplink_asset_id"] = "caller-turn-01"
            (self.root / f"{role}.metadata.json").write_text(json.dumps(metadata))

    @unittest.skipUnless(sys.platform == "linux", "requires Linux namespaces")
    @patch.object(run, "stamp_voice_from_cache", lambda cache, source: source.mkdir())
    @patch.object(run, "executable", lambda name: FIXTURE)
    @patch.object(run, "grade", fixture_grade)
    @patch.dict(os.environ, FIXTURE_STOP_EARLY="1")
    def test_missing_live_rebind_aborts_run(self):
        # The executable exits before the 5 s step. Neither backend can claim a rebind.
        for name in ("moq-native-direct", "ws-opus"):
            output = self.root / name
            with patch.object(run, "voice_matrix", return_value=[VoiceCell(name, "nat-rebind")]):
                with self.assertRaises(subprocess.CalledProcessError):
                    run.run_voice(output, adapter=name, profile="nat-rebind")
            self.assertFalse(output.exists())
            self.assertEqual(list(self.root.iterdir()), [])

    @unittest.skipUnless(sys.platform == "linux", "requires Linux namespaces")
    @patch.object(run, "stamp_voice_from_cache", lambda cache, source: source.mkdir())
    @patch.object(run, "executable", lambda name: FIXTURE)
    @patch.object(run, "grade", fixture_grade)
    @patch.object(run, "VOICE_SEEDS", (1,))
    def test_live_rebind(self):
        for name in ("moq-native-direct", "ws-opus"):
            output = self.root / name
            cell = VoiceCell(name, "nat-rebind")
            with patch.object(run, "voice_matrix", return_value=[cell]):
                run.run_voice(output, adapter=name, profile="nat-rebind")
            folder = output / cell.path / "1"
            self.assertEqual(json.loads((folder / "impairment.report.json").read_text())["rebinds"], 1)
            first, second = json.loads((folder / "adapter.json").read_text())["agent"]["peer_history"]
            self.assertNotEqual(first, second)
            self.assertTrue(first.startswith("10.231.0.1:"))
            self.assertTrue(second.startswith("10.231.0.3:"))

    def test_contended_capture_is_void(self):
        process = MagicMock()
        process.poll.return_value = None
        samples = [dict(time_ns=i * 10**9, idle_s=0, cpu_s=i) for i in range(3)]
        with (patch.object(run, "executable", return_value=FIXTURE),
              patch.object(run.subprocess, "Popen") as spawn,
              patch.object(run, "sample", side_effect=samples),
              patch.object(run.os, "killpg") as cleanup):
            spawn.return_value.__enter__.return_value = process
            with self.assertRaisesRegex(ValueError, "contended host"):
                run.capture(VoiceAdapter("ws-opus", "websocket", "opus"), 750, self.root, self.root)
            cleanup.assert_called_once()

    @unittest.skipUnless(sys.platform == "linux", "requires Linux namespaces")
    @patch.object(run, "stamp_voice_from_cache", lambda cache, source: source.mkdir())
    def test_failed_bind_cleans_stage(self):
        with patch.object(run, "executable", return_value=Path(sys.executable)):
            with self.assertRaises(subprocess.CalledProcessError):
                run.run_voice(self.root / "output", adapter="ws-opus", profile="clean")
        self.assertEqual(list(self.root.iterdir()), [])
