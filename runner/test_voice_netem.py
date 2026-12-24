"""Voice impairment phases measured on real network namespaces."""

import json
import os
import shutil
import subprocess
import sys
import unittest
from unittest.mock import patch

from .test_voice import FIXTURE, Isolated, blame_host, fixture_grade, good_report, stamp_reply
from .voice import run
from .voice.matrix import VOICE_ADAPTERS, VoiceCell, latency_budget, scenario_policy
from .voice.contract import VoiceAdapter


class VoiceNetem(Isolated):
    @unittest.skipUnless(sys.platform == "linux", "requires Linux namespaces")
    @patch.object(run, "stamp_voice_from_cache", stamp_reply)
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
    @patch.object(run, "stamp_voice_from_cache", stamp_reply)
    @patch.object(run, "executable", lambda name: FIXTURE)
    @patch.object(run, "grade", fixture_grade)
    @patch.object(run, "VOICE_SEEDS", (1,))
    @blame_host()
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
    @patch.object(run, "stamp_voice_from_cache", stamp_reply)
    @patch.object(run, "executable", lambda name: FIXTURE)
    @patch.object(run, "VOICE_SEEDS", (1,))
    def test_blackouts_drop_every_packet(self):
        def grade(source, work, destination):
            fixture_grade(source, work, destination)
            report = good_report()
            report["scenario"] = json.loads((work / "metadata.json").read_text())["scenario"]
            (destination / "report.json").write_text(json.dumps(report))

        for name, profile, key in (("moq-native-direct", "blackout-1500-early", "up_bytes"),
                                   ("ws-opus", "blackout-1500-early-tuned", "up_bytes"),
                                   ("ws-opus", "tts-blackout-2000", "down_bytes")):
            with self.subTest(name=name, profile=profile), blame_host():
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

                start, stop = lost["timestamp_ms"], restored["requested_ms"]
                self.assertGreaterEqual(stop - start, scenario_policy(profile)["blackout_ms"])
                self.assertGreater(sent(0, lost["requested_ms"]), 0)
                # Packets already queued still drain: a 500 ms queue plus 30 ms delay.
                self.assertEqual(sent(start + 530, stop), 0)
                self.assertGreater(sent(stop, rows[-1]["timestamp_ms"]), 0)

    @unittest.skipUnless(sys.platform == "linux", "requires Linux namespaces")
    @patch.object(run, "executable", lambda name: FIXTURE)
    @blame_host()
    def test_steps_do_not_wait_for_a_new_process(self):
        # On a busy host a new process waits for a CPU before it does anything.
        slow, work = self.root / "bin", self.root / "work"
        slow.mkdir()
        work.mkdir()
        for name in ("tc", "ip"):
            (slow / name).write_text(f'#!/bin/sh\nsleep 0.5\nexec {shutil.which(name)} "$@"\n')
            (slow / name).chmod(0o755)
        source = self.root / "source"
        stamp_reply(None, source)
        cell = VoiceCell("moq-native-direct", "tts-blackout-500")
        policy = scenario_policy(cell.profile)
        (work / "profile.toml").write_text(cell.profile_text(1))
        with patch.dict(os.environ, PATH=f"{slow}:{os.environ['PATH']}"):
            run.capture(VoiceAdapter(cell.adapter, *VOICE_ADAPTERS[cell.adapter]), latency_budget(policy), source, work)
        lost, restored = json.loads((work / "backend.json").read_text())["phase_evidence"]
        for step in (lost, restored):
            self.assertLess(step["timestamp_ms"] - step["requested_ms"], 500)
        self.assertLess(restored["timestamp_ms"] - lost["timestamp_ms"], policy["blackout_ms"] + 500)

    @unittest.skipUnless(sys.platform == "linux", "requires Linux namespaces")
    @patch.object(run, "stamp_voice_from_cache", stamp_reply)
    @patch.object(run, "executable", lambda name: FIXTURE)
    @patch.object(run, "VOICE_SEEDS", (1,))
    def test_unfair_replies_void_the_run(self):
        # With 50 payloads sent up front, less than half of the reply is left for the loss.
        for name, change, reason in (("moq-native-direct", {"FIXTURE_BURST": "50"}, "unsent when the downlink blackout began"),
                                     ("moq-native-direct", {"FIXTURE_TTS_SPEED": "1000"}, "outran the shared schedule"),
                                     ("ws-opus", {"FIXTURE_TTS_SPEED": "1"}, "fell behind the shared schedule")):
            cell = VoiceCell(name, "tts-blackout-2000")
            with (self.subTest(change), blame_host(), patch.object(run, "voice_matrix", return_value=[cell]), patch.dict(os.environ, change),
                  self.assertRaisesRegex(ValueError, reason)):
                run.run_voice(self.root / "output", adapter=name, profile=cell.profile)
            self.assertEqual(list(self.root.iterdir()), [])

    @unittest.skipUnless(sys.platform == "linux", "requires Linux namespaces")
    def test_queue_entries_are_wire_packets(self):
        script = """
import socket, subprocess, sys
from runner.voice import network
tcp = sys.argv[1] == "tcp"
network.setup()
sink = subprocess.Popen([*network.IN_AGENT, sys.executable, "-c", '''
import socket, sys
sock = socket.socket(type=socket.SOCK_STREAM if sys.argv[1] == "tcp" else socket.SOCK_DGRAM)
sock.bind(("10.231.0.2", 5000))
if sys.argv[1] == "tcp":
    sock.listen()
print(flush=True)
if sys.argv[1] == "tcp":
    sock = sock.accept()[0]
while sock.recv(65536):
    pass
''', sys.argv[1]], stdout=subprocess.PIPE)
sink.stdout.readline()
with socket.socket(type=socket.SOCK_STREAM if tcp else socket.SOCK_DGRAM) as sock:
    sock.connect(("10.231.0.2", 5000))
    # tc reads backlog and qlen one after the other, so hold everything still between them.
    network.qdisc("up", {"delay": "60s"})
    if not tcp:
        sock.setsockopt(socket.IPPROTO_UDP, 103, 1200)  # UDP_SEGMENT, as QUIC stacks batch
    # The first flight of a new TCP connection is ten segments.
    sock.send(bytes(12_000))
    queue = network.counters("up")["qdisc"]
sink.kill()
print(queue["qlen"], queue["backlog"] / queue["qlen"])
"""
        for protocol in ("tcp", "udp"):
            with self.subTest(protocol=protocol):
                output = subprocess.check_output(["unshare", "-Urmn", "--pid", "--fork", "--kill-child",
                                                  sys.executable, "-c", script, protocol], text=True)
                entries, size = map(float, output.split())
                # 12 kB fills at least nine 1500-byte MTUs, each plus the Ethernet header.
                self.assertGreaterEqual(entries, 9)
                self.assertLessEqual(size, 1514)

    @unittest.skipUnless(sys.platform == "linux", "requires Linux namespaces")
    def test_rebind_needs_no_arp(self):
        script = """
import subprocess
from runner.voice import network
network.setup()
network.rotate()
for command in (["ip"], ["ip", "-n", "agent"]):
    print(subprocess.check_output([*command, "neigh", "show", "nud", "permanent"], text=True))
"""
        output = subprocess.check_output(["unshare", "-Urmn", "--pid", "--fork", "--kill-child",
                                          sys.executable, "-c", script], text=True)
        self.assertRegex(output, r"(?m)^10\.231\.0\.2 dev veth-c lladdr .* PERMANENT")
        self.assertRegex(output, r"(?m)^10\.231\.0\.3 dev veth-a lladdr .* PERMANENT")

    @unittest.skipUnless(sys.platform == "linux", "requires Linux namespaces")
    def test_blackout_is_wire_loss_to_tcp(self):
        script = """
import socket, struct, subprocess, sys
from runner.voice import network
network.setup()
network.qdisc("up", {"delay": "50ms"})
sink = subprocess.Popen([*network.IN_AGENT, sys.executable, "-c",
    "import socket; s = socket.create_server(('10.231.0.2', 5000)); print(flush=True); c = s.accept()[0]; c.recv(1)"],
    stdout=subprocess.PIPE)
sink.stdout.readline()
with socket.create_connection(("10.231.0.2", 5000)) as sock:
    network.qdisc("up", {"delay": "50ms", "loss": 1.0})
    sock.setblocking(False)
    sock.send(bytes(14_000))
    info = sock.getsockopt(socket.IPPROTO_TCP, socket.TCP_INFO, 104)
sink.kill()
# tcp_info: tcpi_ca_state is byte 1, tcpi_unacked the fifth u32.
print(info[1], struct.unpack_from("I", info, 24)[0])
"""
        output = subprocess.check_output(["unshare", "-Urmn", "--pid", "--fork", "--kill-child",
                                          sys.executable, "-c", script], text=True)
        state, unacked = map(int, output.split())
        # A local drop would enter TCP_CA_CWR (2) and leave the data unsent.
        self.assertNotEqual(state, 2)
        self.assertGreater(unacked, 1)
