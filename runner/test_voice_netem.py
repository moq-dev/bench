"""Voice impairment phases measured on real network namespaces."""

import json
import os
import shutil
import subprocess
import threading
import tomllib
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from unittest.mock import patch

import tomli_w

from .testing import in_netns, on_linux
from .test_voice import FIXTURE, Isolated, blame_host, fixture_grade, good_report, graded_by, stamp_reply
from .voice import run
from .voice.matrix import VOICE_ADAPTERS, VoiceCell, latency_budget, scenario_policy
from .voice.contract import VoiceAdapter


class Early(VoiceCell):
    def profile_text(self, seed):
        """Move the fixture's rotation and mid-turn loss earlier. Keep the full kernel loss window."""
        data = tomllib.loads(super().profile_text(seed))
        policy = scenario_policy(self.profile)
        steps = data[policy["direction"]]["steps"]
        if "rebind_ms" in policy:
            steps[0]["at"] = "0.5s"
        elif policy.get("start_ms") == 1500:
            # Half the lead-in still leaves over half the stream outside the blackout.
            steps[0]["at"] = "0.75s"
            steps[1]["at"] = f"{0.75 + policy['blackout_ms'] / 1000:g}s"
        return tomli_w.dumps(data)


class VoiceNetem(Isolated):
    def calls(self, cases):
        """Run one matrix per worker. Only the main thread enters subTest and inspects results."""
        thread = threading.local()

        def stamp(cache, source):
            stamp_reply(cache, source)
            (source / "fixture.json").write_text(json.dumps(thread.options))

        def grade(source, work, destination):
            fixture_grade(source, work, destination)
            report = good_report()
            report["scenario"] = json.loads((work / "metadata.json").read_text())["scenario"]
            (destination / "report.json").write_text(json.dumps(report))

        def record(index, cell, options):
            thread.cell, thread.options = cell, options
            output = self.root / str(index)
            with blame_host():
                run.run_voice(output, adapter=cell.adapter, profile=cell.profile)
            return output / cell.path / "1"

        with (graded_by(grade), patch.multiple(
                run, executable=lambda name: FIXTURE, voice_matrix=lambda: [thread.cell],
                stamp_voice_from_cache=stamp, exclusive=nullcontext, VOICE_SEEDS=(1,)),
              ThreadPoolExecutor(len(cases)) as pool):
            return [pool.submit(record, index, *case) for index, case in enumerate(cases)]

    @on_linux
    def test_missing_live_rebind_aborts_run(self):
        # The executable exits before the 5 s step. Neither backend can claim a rebind.
        cases = [(VoiceCell(name, "nat-rebind"), {"stop_early": True}) for name in ("moq-native-direct", "ws-opus")]
        for (cell, _), result in zip(cases, self.calls(cases)):
            with self.subTest(cell=cell), self.assertRaises(subprocess.CalledProcessError):
                result.result()
        self.assertEqual(list(self.root.iterdir()), [])

    @on_linux
    def test_live_rebind(self):
        cases = [(Early(name, "nat-rebind"), {}) for name in ("moq-native-direct", "ws-opus")]
        for (cell, _), result in zip(cases, self.calls(cases)):
            with self.subTest(cell=cell):
                folder = result.result()
                self.assertEqual(json.loads((folder / "impairment.report.json").read_text())["rebinds"], 1)
                first, second = json.loads((folder / "adapter.json").read_text())["agent"]["peer_history"]
                self.assertNotEqual(first, second)
                self.assertTrue(first.startswith("10.231.0.1:"))
                self.assertTrue(second.startswith("10.231.0.3:"))

    @on_linux
    def test_blackouts_drop_every_packet(self):
        cases = [(Early(name, profile), {}) for name, profile in (
            ("moq-native-direct", "blackout-1500-early"), ("ws-opus", "blackout-1500-mid"),
            ("moq-native-direct", "pareto-1500-1500"), ("ws-opus", "tts-blackout-2000"))]

        def capture(row, latency, source, work, *, min_latency=0, capture=run.capture):
            profile = tomllib.loads((work / "profile.toml").read_text())["name"]
            self.assertEqual(latency, 1500 if profile == "pareto-1500-1500" else 750)
            capture(row, latency, source, work, min_latency)

        with patch.object(run, "capture", capture):
            results = self.calls(cases)
        for (cell, _), result in zip(cases, results):
            with self.subTest(cell=cell):
                folder = result.result()
                profile = cell.profile
                key = "down_bytes" if profile == "tts-blackout-2000" else "up_bytes"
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

    @on_linux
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

    @on_linux
    def test_unfair_replies_void_the_run(self):
        # With 50 payloads sent up front, less than half of the reply is left for the loss.
        cases = [(VoiceCell("moq-native-direct", "tts-blackout-2000"), {"burst": 50}),
                 (VoiceCell("moq-native-direct", "tts-blackout-2000"), {"speed": 1000}),
                 (VoiceCell("ws-opus", "tts-blackout-2000"), {"speed": 1})]
        reasons = ("unsent when the downlink blackout began", "outran the shared schedule", "fell behind the shared schedule")
        for (_, change), reason, result in zip(cases, reasons, self.calls(cases), strict=True):
            with self.subTest(change), self.assertRaisesRegex(ValueError, reason):
                result.result()
        self.assertEqual(list(self.root.iterdir()), [])

    @on_linux
    def test_queue_entries_are_wire_packets(self):
        script = """
import socket, subprocess, sys
from runner import netns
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
    netns.impair_packets(network.LINKS["up"], {"delay": "60s"})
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
                output = in_netns("-c", script, protocol)
                entries, size = map(float, output.split())
                # 12 kB fills at least nine 1500-byte MTUs, each plus the Ethernet header.
                self.assertGreaterEqual(entries, 9)
                self.assertLessEqual(size, 1514)

    @on_linux
    def test_rebind_needs_no_arp(self):
        script = """
import subprocess
from unittest.mock import patch
from runner.voice import network
agent_mac = network.setup()
with patch.object(subprocess, "Popen", side_effect=AssertionError("fork during rebind")):
    network.rotate(agent_mac)
for command in (["ip"], ["ip", "-n", "agent"]):
    print(subprocess.check_output([*command, "neigh", "show", "nud", "permanent"], text=True))
"""
        output = in_netns("-c", script)
        self.assertRegex(output, r"(?m)^10\.231\.0\.2 dev veth-c lladdr .* PERMANENT")
        self.assertRegex(output, r"(?m)^10\.231\.0\.3 dev veth-a lladdr .* PERMANENT")

    @on_linux
    def test_blackout_is_wire_loss_to_tcp(self):
        script = """
import socket, struct, subprocess, sys
from runner import netns
from runner.voice import network
network.setup()
netns.impair_packets(network.LINKS["up"], {"delay": "50ms"})
sink = subprocess.Popen([*network.IN_AGENT, sys.executable, "-c",
    "import socket; s = socket.create_server(('10.231.0.2', 5000)); print(flush=True); c = s.accept()[0]; c.recv(1)"],
    stdout=subprocess.PIPE)
sink.stdout.readline()
with socket.create_connection(("10.231.0.2", 5000)) as sock:
    netns.impair_packets(network.LINKS["up"], {"delay": "50ms", "loss": 1.0})
    sock.setblocking(False)
    sock.send(bytes(14_000))
    info = sock.getsockopt(socket.IPPROTO_TCP, socket.TCP_INFO, 104)
sink.kill()
# tcp_info: tcpi_ca_state is byte 1, tcpi_unacked the fifth u32.
print(info[1], struct.unpack_from("I", info, 24)[0])
"""
        output = in_netns("-c", script)
        state, unacked = map(int, output.split())
        # A local drop would enter TCP_CA_CWR (2) and leave the data unsent.
        self.assertNotEqual(state, 2)
        self.assertGreater(unacked, 1)
