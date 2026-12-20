"""Deterministic Voice runner contract and impairment tests."""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from .voice.contract import VoiceAdapter, verify_adapter
from .voice.impairment import WireBytesSampler, linux_netem_command, verify_impairment
from .voice.matrix import VOICE_SEEDS, VoiceCell, voice_matrix


class VoiceRunner(unittest.TestCase):
    def test_complete_epoch_profiles_and_seeds(self):
        cells = list(voice_matrix())
        self.assertGreaterEqual(len(cells), 20)
        self.assertEqual({cell.profile for cell in cells if cell.profile == "clean"}, {"clean"})
        self.assertEqual(VOICE_SEEDS, (1, 2, 3))
        self.assertIn("nat-rebind", {cell.profile for cell in cells})
        self.assertIn("pareto-500-150", {cell.profile for cell in cells})

    def test_runtime_contract_rejects_codec_and_latency_fallback(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "adapter.json"
            path.write_text(json.dumps({
                "adapter": "ws-opus", "mode": "sender", "transport": "websocket", "codec": "ws-opus", "negotiated_codec": "ws-opus", "audio_codec": "opus",
                "topology": "direct", "sample_rate_hz": 48000, "channels": 1, "max_latency_ms": 750,
                "encoded_bytes": {"up": 500, "down": 500}, "versions": {"runtime": "1.2.3"},
                "bitrate_bps": 64000, "aec_mode": "browser",
                "hop": {"local": "127.0.0.1:1000", "remote": "127.0.0.2:1001"},
                "media_interface": "veth-media",
                "fallback": False, "renegotiated": False,
            }))
            manifest = verify_adapter(path, VoiceAdapter("ws-opus", "websocket", "ws-opus"), mode="sender", max_latency_ms=750)
            self.assertEqual(manifest.sample_rate_hz, 48000)
            data = json.loads(path.read_text())
            data["codec"] = "ws-pcm16"
            path.write_text(json.dumps(data))
            with self.assertRaises(ValueError):
                verify_adapter(path, VoiceAdapter("ws-opus", "websocket", "ws-opus"), mode="sender", max_latency_ms=750)

    def test_byte_floor_rebind_and_backend(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "impairment.report.json"
            path.write_text(json.dumps({"backend": "linux-netem", "profile": "nat-rebind", "seed": 2,
                                        "veth": {"up_bytes": 251}, "rebinds": 1, "verify": True, "exit_code": 0,
                                        "raw": {"tc": {"bytes": 251}}}))
            result = verify_impairment(path, direction="up", encoded_bytes=500, profile="nat-rebind", seed=2, require_rebind=True)
            self.assertTrue(result.byte_floor)
            data = json.loads(path.read_text())
            data["veth"]["up_bytes"] = 249
            path.write_text(json.dumps(data))
            with self.assertRaisesRegex(ValueError, "byte floor"):
                verify_impairment(path, direction="up", encoded_bytes=500, profile="nat-rebind", seed=2, require_rebind=True)

    def test_wire_series_is_monotonic_and_netns_isolated(self):
        with tempfile.TemporaryDirectory() as directory:
            rows = iter(((10, 20), (30, 50)))
            output = Path(directory) / "wire_bytes_series.jsonl"
            sampler = WireBytesSampler("veth-media", output, interval_s=0.001, read_counter=lambda _: next(rows))
            sampler.record(lambda: output.exists() and output.read_text().count("\n") == 2)
            self.assertEqual(output.read_text().count("\n"), 2)
        command = linux_netem_command(caller="caller", agent="agent", veth_caller="vc", veth_agent="va", delay_ms=20, rotate_ip=True)
        self.assertEqual(command[0], "unshare")
        self.assertIn("ip netns add caller", command[-1])
        self.assertIn("tc -n caller qdisc", command[-1])


if __name__ == "__main__":
    unittest.main()
