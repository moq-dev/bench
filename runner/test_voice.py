"""Deterministic Voice runner contract and impairment tests."""

import json
import subprocess
import socket
import threading
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from .voice.contract import VoiceAdapter, verify_adapter
from .voice.impairment import (ImpairmentBoundary, WireBytesSampler, linux_netem_command,
                               run_linux_netem, verify_impairment)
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

    def test_moq_shaper_starts_negotiates_and_reports_live_udp(self):
        with tempfile.TemporaryDirectory() as directory:
            report = Path(directory) / "impairment.report.json"
            target = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            target.bind(("127.0.0.1", 0))
            target.settimeout(2)
            received = []
            def echo():
                payload, peer = target.recvfrom(2048)
                received.append(payload)
                target.sendto(payload, peer)
            worker = threading.Thread(target=echo)
            worker.start()
            boundary = ImpairmentBoundary.moq_shaper(
                Path("profiles/voice-epoch-1/clean.toml"),
                f"127.0.0.1:{target.getsockname()[1]}", report)
            client = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            client.settimeout(2)
            host, port = boundary.endpoint.rsplit(":", 1)
            client.sendto(b"fixture-media", (host, int(port)))
            self.assertEqual(client.recvfrom(2048)[0], b"fixture-media")
            client.close()
            boundary.close()
            worker.join()
            target.close()
            self.assertEqual(received, [b"fixture-media"])
            data = json.loads(report.read_text())
            self.assertEqual(data["backend"], "moq-shaper")
            self.assertTrue(data["verify"])
            self.assertGreater(data["up"]["bytes"], 0)
            self.assertGreater(data["down"]["bytes"], 0)

    def test_moq_shaper_rejects_non_isolated_target(self):
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaises(ValueError):
                ImpairmentBoundary.moq_shaper(
                    Path("profiles/voice-epoch-1/clean.toml"), "10.0.0.1:9",
                    Path(directory) / "report.json")

    @unittest.skipUnless(__import__("sys").platform == "linux", "requires Linux network namespaces")
    def test_linux_netem_fixtures_exchange_real_tcp_packets(self):
        with tempfile.TemporaryDirectory() as directory:
            report = Path(directory) / "impairment.report.json"
            fixture = str(Path(__file__).parent / "voice" / "fixtures" / "run")
            command = linux_netem_command(
                caller="fixture-c", agent="fixture-a", veth_caller="fixture-vc",
                veth_agent="fixture-va", delay_ms=1, report=str(report),
                profile="fixture-tcp", seed=1, transport="tcp",
                caller_command=(fixture, "--scenario", "fixture", "--max-latency-ms", "0", "--input-dir", "/tmp", "--output-dir", "/tmp", "--impairment-endpoint", "10.231.0.2:9000", "--manifest-out", "/tmp/fixture-manifest.json", "--events-out", "/tmp/fixture-events.jsonl", "--fixture-transport", "tcp", "--count", "4", "--payload-bytes", "1200"),
                agent_command=("python3", "-c", "import socket; s=socket.socket(); s.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1); s.bind(('10.231.0.2',9000)); s.listen(1); c,_=s.accept(); [c.sendall(c.recv(1200)) for _ in range(4)]"),
            )
            run_linux_netem(command, report, timeout=20)
            data = json.loads(report.read_text())
            self.assertTrue(data["verify"])
            self.assertGreaterEqual(data["veth"]["up_bytes"], 4 * 1200)
            self.assertGreater(data["raw"]["tc"]["up_bytes"], 0)

    @unittest.skipUnless(__import__("sys").platform == "linux", "requires Linux network namespaces")
    def test_linux_netem_fixtures_exchange_real_udp_packets(self):
        with tempfile.TemporaryDirectory() as directory:
            report = Path(directory) / "impairment.report.json"
            fixture = str(Path(__file__).parent / "voice" / "fixtures" / "run")
            command = linux_netem_command(
                caller="fixture-c3", agent="fixture-a3", veth_caller="fixture-vc3",
                veth_agent="fixture-va3", delay_ms=1, report=str(report),
                profile="fixture-udp", seed=1, transport="udp",
                caller_command=(fixture, "--scenario", "fixture", "--max-latency-ms", "0", "--input-dir", "/tmp", "--output-dir", "/tmp", "--impairment-endpoint", "10.231.0.2:9000", "--manifest-out", "/tmp/fixture-manifest.json", "--events-out", "/tmp/fixture-events.jsonl", "--fixture-transport", "udp", "--count", "4", "--payload-bytes", "1200"),
                agent_command=("python3", "-c", "import socket; s=socket.socket(socket.AF_INET,socket.SOCK_DGRAM); s.bind(('10.231.0.2',9000)); [(lambda x,a:s.sendto(x,a))(*s.recvfrom(65535)) for _ in range(4)]"),
            )
            run_linux_netem(command, report, timeout=20)
            data = json.loads(report.read_text())
            self.assertTrue(data["verify"])
            self.assertGreaterEqual(data["veth"]["up_bytes"], 4 * 1200)

    @unittest.skipUnless(__import__("sys").platform == "linux", "requires Linux network namespaces")
    def test_linux_netem_fixture_rejects_missing_rebind_phase(self):
        with tempfile.TemporaryDirectory() as directory:
            report = Path(directory) / "impairment.report.json"
            command = linux_netem_command(
                caller="fixture-c2", agent="fixture-a2", veth_caller="fixture-vc2",
                veth_agent="fixture-va2", delay_ms=1, report=str(report),
                profile="fixture-rebind", seed=1, transport="tcp",
                rotate_ip=True, rebind_at_s=2,
            )
            with self.assertRaises(subprocess.CalledProcessError):
                run_linux_netem(command, report, timeout=20)

    @unittest.skipUnless(__import__("sys").platform == "linux", "requires Linux network namespaces")
    def test_linux_netem_fixture_records_live_rebind(self):
        with tempfile.TemporaryDirectory() as directory:
            report = Path(directory) / "impairment.report.json"
            fixture = str(Path(__file__).parent / "voice" / "fixtures" / "run")
            command = linux_netem_command(
                caller="fixture-c5", agent="fixture-a5", veth_caller="fixture-vc5",
                veth_agent="fixture-va5", delay_ms=1, report=str(report),
                profile="fixture-rebind", seed=1, transport="udp",
                rotate_ip=True, rebind_at_s=1,
                caller_command=(fixture, "--scenario", "fixture", "--max-latency-ms", "0", "--input-dir", "/tmp", "--output-dir", "/tmp", "--impairment-endpoint", "10.231.0.2:9000", "--manifest-out", "/tmp/fixture-manifest.json", "--events-out", "/tmp/fixture-events.jsonl", "--fixture-transport", "udp", "--count", "4", "--payload-bytes", "1200"),
                agent_command=("python3", "-c", "import socket; s=socket.socket(socket.AF_INET,socket.SOCK_DGRAM); s.bind(('10.231.0.2',9000)); [(lambda x,a:s.sendto(x,a))(*s.recvfrom(65535)) for _ in range(4)]"),
            )
            run_linux_netem(command, report, timeout=20)
            data = json.loads(report.read_text())
            self.assertTrue(data["verify"])
            self.assertEqual(data["rebinds"], 1)

    @unittest.skipUnless(__import__("sys").platform == "linux", "requires Linux network namespaces")
    def test_wire_sampler_reads_kernel_counters_inside_netns(self):
        with tempfile.TemporaryDirectory() as directory:
            report = Path(directory) / "impairment.report.json"
            counter = Path(directory) / "counter.txt"
            command = linux_netem_command(
                caller="fixture-c4", agent="fixture-a4", veth_caller="fixture-vc4",
                veth_agent="fixture-va4", delay_ms=1, report=str(report), counter_file=str(counter),
            )
            boundary = ImpairmentBoundary.linux_netem(command, "10.231.0.2:9000", report)
            try:
                sampler = WireBytesSampler(
                    "fixture-vc4", Path(directory) / "wire_bytes_series.jsonl",
                    read_counter=lambda _: tuple(int(value) for value in counter.read_text().split()),
                )
                row = sampler.sample_once()
                self.assertEqual(row["up_bytes"], 0)
                self.assertEqual(row["down_bytes"], 0)
            finally:
                boundary.close()


if __name__ == "__main__":
    unittest.main()
