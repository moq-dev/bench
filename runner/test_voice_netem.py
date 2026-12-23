"""Voice impairment phases measured on real network namespaces."""

import json
import os
import subprocess
import sys
import unittest
from unittest.mock import patch

from .test_voice import FIXTURE, Isolated, fixture_grade, good_report
from .voice import run
from .voice.matrix import VoiceCell


class VoiceNetem(Isolated):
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

    @unittest.skipUnless(sys.platform == "linux", "requires Linux namespaces")
    @patch.object(run, "stamp_voice_from_cache", lambda cache, source: source.mkdir())
    @patch.object(run, "executable", lambda name: FIXTURE)
    @patch.object(run, "VOICE_SEEDS", (1,))
    def test_blackouts_drop_every_packet(self):
        def grade(source, work, destination):
            fixture_grade(source, work, destination)
            report = good_report()
            report["scenario"] = json.loads((work / "metadata.json").read_text())["scenario"]
            (destination / "report.json").write_text(json.dumps(report))

        for name, profile, key in (("moq-native-direct", "blackout-500-early", "up_bytes"),
                                   ("ws-opus", "blackout-500-early-tuned", "up_bytes"),
                                   ("moq-native-direct", "tts-blackout-500", "down_bytes")):
            with self.subTest(name=name, profile=profile):
                output = self.root / f"{name}-{profile}"
                cell = VoiceCell(name, profile)
                # The runner's own checks require these downlink captures.
                def capture(row, latency, source, work, capture=run.capture):
                    self.assertEqual(latency, 1500 if profile.endswith("-tuned") else 750)
                    capture(row, latency, source, work)
                    for item in ("downlink.wav", "downlink_timestamps.json"):
                        (work / item).write_bytes(b"test-only")
                with (patch.object(run, "voice_matrix", return_value=[cell]), patch.object(run, "grade", grade),
                      patch.object(run, "capture", capture)):
                    run.run_voice(output, adapter=name, profile=profile)
                folder = output / cell.path / "1"
                raw = json.loads((folder / "impairment.report.json").read_text())["raw"]
                lost, restored = raw["phase_evidence"]
                rows = [json.loads(line) for line in (folder / "wire_bytes_series.jsonl").read_text().splitlines()]

                def sent(low, high):
                    window = [row[key] for row in rows if low <= row["timestamp_ms"] <= high]
                    return window[-1] - window[0]

                start, stop = lost["timestamp_ms"], restored["timestamp_ms"]
                self.assertGreaterEqual(stop - start, 500)
                self.assertGreater(sent(0, start), 0)
                # Packets queued before the blackout still serve their delay.
                self.assertEqual(sent(start + 100, stop), 0)
                self.assertGreater(sent(stop, rows[-1]["timestamp_ms"]), 0)

    @unittest.skipUnless(sys.platform == "linux", "requires Linux namespaces")
    def test_tcp_queues_single_wire_packets(self):
        script = """
import json, socket, subprocess, sys, threading
from runner.voice import network
network.setup()
network.qdisc("up", {"delay": "10ms", "rate": {"bits_per_second": 20_000_000, "burst": 1500, "queue": "500ms"}})
sink = subprocess.Popen([*network.IN_AGENT, sys.executable, "-c",
    "import socket; s = socket.create_server(('10.231.0.2', 5000)); print(flush=True); c = s.accept()[0]\\nwhile c.recv(65536): pass"],
    stdout=subprocess.PIPE)
sink.stdout.readline()
with socket.create_connection(("10.231.0.2", 5000)) as sock:
    sender = threading.Thread(target=sock.sendall, args=(bytes(2_000_000),))
    sender.start()
    largest = 0
    while sender.is_alive():
        queue = network.counters("up")["qdisc"]
        if queue["qlen"]:
            largest = max(largest, queue["backlog"] / queue["qlen"])
    sender.join()
sink.wait()
print(largest)
"""
        output = subprocess.check_output(["unshare", "-Urmn", "--pid", "--fork", "--kill-child",
                                          sys.executable, "-c", script], text=True)
        # One queue entry is at most one Ethernet frame: 1500-byte MTU plus header.
        self.assertTrue(0 < float(output) <= 1514, output)
