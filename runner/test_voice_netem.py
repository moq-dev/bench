"""Voice impairment phases measured on real network namespaces."""

import json
import os
import shutil
import subprocess
import sys
import threading
import tomllib
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from pathlib import Path
from unittest.mock import patch

import tomli_w

from grader.stamp import VOICE_ROLES
from grader.voice import registry
from grader.voice.recovery import graded_outages
from .testing import in_netns, on_linux
from .test_voice import FIXTURE, Isolated, blame_host, fixture_grade, fixture_inputs, graded_by, stamp_reply
from . import netns, wire
from .voice import matrix, run
from .voice.impairment import verify_impairment
from .voice.matrix import POLICY, VOICE_ROWS, VoiceCell, VoiceRow, latency_budget, scenario_policy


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
    def _long_tts(self):
        return "tts-blackout-1500-mid" if registry.SELECTED.number >= 4 else "tts-blackout-2000"

    def _wide_budget(self):
        return 5000 if registry.SELECTED.number >= 4 else 3000

    def test_phase_schedule_uses_shared_netns_validation(self):
        phases = [dict(phase=0, counter=1, scheduled_ms=10, timestamp_ms=11, requested_ms=10)]
        wire.verify_phase_schedule(phases)
        with self.assertRaisesRegex(ValueError, "off schedule"):
            wire.verify_phase_schedule([dict(phase=0, counter=1, scheduled_ms=10, timestamp_ms=1011)])

    @on_linux
    @patch.object(run, "voice_inputs", fixture_inputs(stamp_reply))
    @patch.object(VoiceRow, "executable", FIXTURE)
    @blame_host()
    def test_resume_after_failed_grade(self):
        output = self.root / "diagnostic"
        cell = VoiceCell("ws-opus", "clean")
        grades = []

        def grade(source, work, destination):
            self.assertFalse((work / "profile.toml").exists())
            seed = json.loads((work / "backend.json").read_text())["seed"]
            grades.append(seed)
            if grades == [3, 1]:
                raise ValueError("failed grade")
            fixture_grade(source, work, destination)

        with patch.object(run, "voice_matrix", return_value=[cell]), graded_by(grade):
            with self.assertRaisesRegex(ValueError, "failed grade"):
                run.run_voice(output, seeds=[3, 1], keep_failed=True)
            self.assertEqual(grades, [3, 1])
            failed = self.root / "diagnostic.failed/work"
            for name in ("evidence/host.jsonl", "evidence/stderr.log", "timestamps.json", "adapter.json", "backend.json"):
                self.assertTrue((failed / name).is_file(), name)
            self.assertEqual(list((output / cell.path).iterdir()), [output / cell.path / "3"])
            self.assertFalse((output / "index.json").exists())
            run.run_voice(output, seeds=[3, 1], resume=True)
            self.assertEqual(grades, [3, 1, 1])
            (output / cell.path / "3/conversation.wav").write_bytes(b"changed")
            run.run_voice(output, seeds=[3, 1], resume=True)
            self.assertEqual(grades, [3, 1, 1, 3])
            self.assertFalse((output / "index.json").exists())
            # Even rows that cannot enforce a bound must run when the request changes.
            run.run_voice(output, seeds=[1], resume=True, max_latency_ms=800)
            self.assertEqual(grades, [3, 1, 1, 3, 1])
            (output / "index.json").write_text("published")
            with self.assertRaisesRegex(ValueError, "cannot resume"):
                run.run_voice(output, resume=True)
            self.assertEqual((output / "index.json").read_text(), "published")

    def calls(self, cases, seconds=1):
        """Run one matrix per worker. Only the main thread enters subTest and inspects results."""
        thread = threading.local()

        programs = [self.fixture(seconds=seconds, **options) for _, options in cases]

        def record(index, cell):
            thread.cell, thread.program = cell, programs[index]
            output = self.root / str(index)
            with blame_host():
                run.run_voice(output, adapter=cell.adapter, profile=cell.profile)
            return output / cell.path / "1"

        with (graded_by(fixture_grade), patch.object(VoiceRow, "executable", property(lambda _: thread.program)),
              patch.multiple(run, voice_matrix=lambda: [thread.cell], voice_inputs=fixture_inputs(stamp_reply),
                             exclusive=nullcontext, VOICE_SEEDS=(1,)),
              ThreadPoolExecutor(len(cases)) as pool):
            return [pool.submit(record, index, cell) for index, (cell, _) in enumerate(cases)]

    def capture_fixture(self, cell, **options):
        source, work = self.root / f"{cell.profile}-corpus", self.root / cell.profile
        stamp_reply(None, source)
        corpus = source / "corpus.json"
        corpus.write_text(json.dumps(dict(json.loads(corpus.read_text()), transcript="private words", entities=["private name"])))
        work.mkdir()
        policy = scenario_policy(cell.profile)
        with patch.object(VoiceRow, "executable", self.fixture(**options)):
            run.capture(VOICE_ROWS[cell.adapter], latency_budget(policy), source, work,
                        policy=policy, profile=cell.profile_text(1), keep_failed=True)
        return work

    @on_linux
    @blame_host()
    @patch.dict(os.environ, MOQ_TEST="private words", HTTP_PROXY="http://proxy.invalid", https_proxy="private name")
    def test_roles_receive_only_isolated_inputs_and_environment(self):
        near, reply = (VOICE_ROLES[POLICY[key]][1] for key in ("uplink_asset_id", "downlink_asset_id"))
        for cell in (VoiceCell("ws-opus", "clean"), VoiceCell("moq-js-direct", "aec")):
            work = self.capture_fixture(cell, inspect=True)
            policy = scenario_policy(cell.profile)
            for role, own, peer, duration in (("caller", near, reply, 1000), ("agent", reply, near, 2000)):
                with self.subTest(cell=cell, role=role):
                    output = work / role
                    view = json.loads((output / "view.json").read_text())
                    self.assertEqual(view["stdin"], "")
                    self.assertEqual(view["supervisor"][1:], ["-m", "runner.voice.network", ""])
                    self.assertFalse(any(key.startswith("MOQ_") or key.lower().endswith("_proxy") for key in view["env"]))
                    self.assertTrue(view["scratch"].endswith(f"/{role}"))
                    self.assertEqual(set(view["control"]), {"done", "first_audio"})
                    captures = {"audio.wav", "timestamps.json"} if role == "agent" else {"downlink.wav", "downlink_timestamps.json"}
                    self.assertEqual(set(view["outputs"]), captures | {
                        role, f"{role}.json", f"{role}.metadata.json", f"{role}.events.jsonl"})
                    argv = view["argv"]
                    flags = dict(zip(argv[1::2], argv[2::2], strict=True))
                    self.assertEqual(Path(flags["--output-dir"]), output)
                    self.assertEqual(Path(flags["--manifest-out"]), output / f"{role}.json")
                    self.assertEqual(Path(flags["--events-out"]), output / f"{role}.events.jsonl")
                    self.assertFalse(Path(flags["--control-dir"]).is_relative_to(work))
                    audio = Path(flags["--input-audio"])
                    self.assertTrue(audio.is_absolute())
                    self.assertEqual(audio.parts[-3:], ("inputs", role, own))
                    self.assertEqual(float(flags["--peer-audio-ms"]), duration)
                    inputs = {own: 0o444}
                    if role == "caller" and cell.profile == "aec":
                        rir = VOICE_ROLES[policy["rir_asset_id"]][1]
                        inputs[rir] = 0o444
                        self.assertEqual(Path(flags["--aec-rir-wav"]), audio.parent / rir)
                        params = json.loads(flags["--aec-params"])
                        self.assertGreater(params.pop("echo_gain"), 0)
                        self.assertEqual(params, {k: policy[k] for k in ("acoustic_delay_ms", "enr_db", "far_lead_ms")})
                    self.assertEqual(view["inputs"], inputs)
                    other = "agent" if role == "caller" else "caller"
                    for private in (peer, str(work / other), "profile.toml", "host.jsonl", "wire_bytes_series.jsonl",
                                    "backend.json", "stderr.log", "corpus.json", "private words", "private name", "pilot_seed"):
                        self.assertNotIn(private, json.dumps(view))

    @on_linux
    def test_compiler_during_capture_fails_loud(self):
        for role, profile in (("caller", "clean"), ("agent", "aec")):
            with self.subTest(role=role), self.assertRaises(RuntimeError) as error:
                self.capture_fixture(VoiceCell("moq-js-direct", profile), compile=role)
            for tool in ("bun", "cargo", "cc", "esbuild", "go", "npm", "npx", "rustc"):
                self.assertIn(f"{tool} ran during a capture", str(error.exception))

    @on_linux
    def test_adapter_cannot_modify_staged_audio(self):
        with self.assertRaisesRegex(ValueError, "changed its staged Voice inputs"):
            self.capture_fixture(VoiceCell("ws-opus", "clean"), touch="caller")

    @on_linux
    def test_missing_live_rebind_aborts_run(self):
        # The executable exits before the 5 s step. Neither backend can claim a rebind.
        cases = [(VoiceCell(name, "nat-rebind"), {}) for name in ("moq-native-direct", "ws-opus")]
        for (cell, _), result in zip(cases, self.calls(cases)):
            with self.subTest(cell=cell), self.assertRaises(subprocess.CalledProcessError):
                result.result()
        self.assertEqual(list(self.root.iterdir()), [])

    @on_linux
    def test_live_rebind(self):
        cases = [(Early(name, "nat-rebind"), {}) for name in ("moq-native-direct", "ws-opus")]
        for (cell, _), result in zip(cases, self.calls(cases, seconds=1.5)):
            with self.subTest(cell=cell):
                folder = result.result()
                self.assertEqual(json.loads((folder / "impairment.report.json").read_text())["rebinds"], 1)
                first, second = json.loads((folder / "adapter.json").read_text())["agent"]["peer_history"]
                backend = json.loads((folder / "backend.json").read_text())
                self.assertEqual(backend["phase_evidence"][0]["addresses"], ["10.231.0.3"])
                self.assertEqual([flow["local"] for flow in backend["flows"]], [first, second])
                for flow in backend["flows"]:
                    self.assertEqual(flow["remote"], backend["target"])
                    self.assertEqual(flow["interface"], "veth-c")
                    if cell.adapter == "ws-opus":
                        self.assertEqual(flow["protocol"], "tcp")
                        self.assertIs(flow["established"], True)
                self.assertNotEqual(first, second)
                self.assertTrue(first.startswith("10.231.0.1:"))
                self.assertTrue(second.startswith("10.231.0.3:"))

    @on_linux
    def test_rotation_without_a_new_media_flow(self):
        # Epoch 3 voids a real rotation without migration. Run the identical link in Epoch 4.
        cell = Early("moq-native-direct", "nat-rebind")
        if POLICY["epoch"] < 4:
            with self.assertRaises(subprocess.CalledProcessError):
                self.calls([(cell, dict(stay=True))], seconds=1.5)[0].result()
            subprocess.run([sys.executable, "-m", "unittest", self.id()], check=True,
                           env=os.environ | {registry.VARIABLE: "4"})
            return
        cases = [(cell, dict(stay=True)), (cell, dict(stay=True, detect=True)), (cell, {})]
        for (_, options), result in zip(cases, self.calls(cases, seconds=1.5), strict=True):
            with self.subTest(options=options):
                folder = result.result()
                backend = json.loads((folder / "backend.json").read_text())
                raw = json.loads((folder / "adapter.json").read_text())
                self.assertEqual(backend["rebinds"], int(not options.get("stay")))
                self.assertIs(backend["rebind_verified"], True)
                self.assertEqual(backend["phase_evidence"][0]["addresses"], ["10.231.0.3"])
                if options.get("stay") and not options.get("detect"):
                    self.assertIsNone(backend["rebind_detected_ms"])
                else:
                    self.assertGreater(backend["rebind_detected_ms"], 0)
                    self.assertEqual(backend["rebind_detected_ms"],
                                     raw["rebind_detected_monotonic_ms"] - backend["anchor_ms"])
                # A manifest claiming a migration cannot make the kernel observe one or vice versa.
                backend["rebinds"] = 1 - backend["rebinds"]
                (folder / "backend.json").write_text(json.dumps(backend))
                with self.assertRaisesRegex(ValueError, "rebinds"):
                    run.verify_call(folder, cell, 1, 0, latency_budget(scenario_policy(cell.profile)))

    @on_linux
    def test_blackouts_drop_every_packet(self):
        cases = [(VoiceCell(name, profile), {}) for name, profile in (
            ("moq-native-direct", "blackout-1500-mid"), ("ws-opus", "blackout-1500-mid"),
            ("moq-native-direct", f"blackout-1500-mid-max-{self._wide_budget()}"), ("ws-opus", self._long_tts()))]

        def capture(row, latency, source, work, *, capture=run.capture, **options):
            profile = tomllib.loads(options["profile"])["name"]
            self.assertEqual(latency, self._wide_budget() if profile == f"blackout-1500-mid-max-{self._wide_budget()}" else registry.policy()["default_max_latency_ms"])
            return capture(row, latency, source, work, **options)

        with patch.object(run, "capture", capture):
            results = self.calls(cases, seconds=3.5)
        for (cell, _), result in zip(cases, results):
            with self.subTest(cell=cell):
                folder = result.result()
                profile = cell.profile
                key = "down_bytes" if profile == self._long_tts() else "up_bytes"
                raw = json.loads((folder / "impairment.report.json").read_text())["raw"]
                lost, restored = raw["phase_evidence"]
                self.assertEqual(lost["loss_by_direction"], {"up": 1, "down": 1})
                self.assertEqual(restored["loss_by_direction"], {"up": 0, "down": 0})
                rows = [json.loads(line) for line in (folder / "wire_bytes_series.jsonl").read_text().splitlines()]

                def sent(low, high, key=key):
                    window = [row[key] for row in rows if low <= row["timestamp_ms"] <= high]
                    return window[-1] - window[0]

                start, stop = lost["timestamp_ms"], restored["requested_ms"]
                self.assertGreaterEqual(stop - start, scenario_policy(profile)["blackout_ms"])
                self.assertGreater(sent(0, lost["requested_ms"]), 0)
                # Packets already queued still drain: a 500 ms queue plus 30 ms delay.
                for way in ("up_bytes", "down_bytes"):
                    self.assertEqual(sent(start + 530, stop, way), 0)
                self.assertGreater(sent(stop, rows[-1]["timestamp_ms"]), 0)

    @on_linux
    @blame_host()
    def test_a_reply_can_drop_as_it_starts(self):
        with patch.object(matrix, "POLICY", registry.policy(registry.EPOCHS[4])):
            cell = VoiceCell("ws-opus", "tts-blackout-500-start")
            work = self.capture_fixture(cell, seconds=2)
            backend = json.loads((work / "backend.json").read_text())
            encoded = json.loads((work / "caller/caller.json").read_text())["encoded_bytes"]["down"]
            verdict = verify_impairment(work / "backend.json", direction="down", encoded_bytes=encoded, profile=cell.profile, seed=1, require_live_reply=True)
        lost, restored = backend["phase_evidence"]
        self.assertEqual((lost["at_s"], lost["scheduled_ms"]), (0, backend["anchor_ms"]))
        self.assertGreaterEqual(restored["timestamp_ms"] - lost["timestamp_ms"], 500)
        self.assertGreater(backend["blackout"]["drops"], 0)
        self.assertGreaterEqual(verdict.unsent_share, 0.5)

    @on_linux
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
        cell = VoiceCell("moq-native-direct", "tts-blackout-500-mid")
        policy = scenario_policy(cell.profile)
        with (patch.dict(os.environ, PATH=f"{slow}:{os.environ['PATH']}"),
              patch.object(VoiceRow, "executable", self.fixture(seconds=2))):
            run.capture(VOICE_ROWS[cell.adapter], latency_budget(policy), source, work, policy=policy, profile=cell.profile_text(1))
        lost, restored = json.loads((work / "backend.json").read_text())["phase_evidence"]
        for step in (lost, restored):
            self.assertLess(step["timestamp_ms"] - step["requested_ms"], 500)
        self.assertLess(restored["timestamp_ms"] - lost["timestamp_ms"], policy["blackout_ms"] + 500)

    @on_linux
    def test_unfair_replies_void_the_run(self):
        # With 50 payloads sent up front, less than half of the reply is left for the loss.
        long_tts = "tts-blackout-500-mid"
        cases = [(VoiceCell("moq-native-direct", long_tts), {"burst": 100}),
                 (VoiceCell("moq-native-direct", long_tts), {"speed": 1000}),
                 (VoiceCell("ws-opus", long_tts), {"speed": 1})]
        reasons = ("unsent when the downlink blackout began", "outran the shared schedule", "fell behind the shared schedule")
        for (_, change), reason, result in zip(cases, reasons, self.calls(cases, seconds=3.5), strict=True):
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
_, agent_mac = network.setup()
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


@unittest.skipUnless(graded_outages("nat-rebind"), "only Epoch 4 and later grade a call that never recovers")
class StagedRebind(Isolated):
    calls = VoiceNetem.calls

    @on_linux
    def test_live_calls_with_and_without_recovery(self):
        cases = [(Early(name, "nat-rebind"), {"stay": stuck, "detect": name != "ws-opus"}) for name in ("moq-native-direct", "ws-opus") for stuck in (False, True)]
        for (cell, options), result in zip(cases, self.calls(cases, seconds=1.5), strict=True):
            with self.subTest(cell=cell, **options):
                folder = result.result()
                backend, manifest = (json.loads((folder / name).read_text()) for name in ("backend.json", "adapter.json"))
                self.assertIs(backend["rebind_verified"], True)
                self.assertAlmostEqual(backend["rebind_ms"], 500, delta=500)
                self.assertEqual(backend["rebinds"], int(not options["stay"]))
                self.assertEqual(len(manifest["agent"]["peer_history"]), 1 + backend["rebinds"])
                self.assertEqual(manifest["agent"]["tts_handoff_ms"] == [], options["stay"])
                # Only the UDP fixture checks for the new address as a detection signal.
                if options["stay"] and cell.adapter == "ws-opus":
                    self.assertIsNone(backend["rebind_detected_ms"])
                else:
                    self.assertGreater(backend["rebind_detected_ms"], backend["rebind_ms"] - 100)

    @on_linux
    @patch.object(run, "voice_inputs", fixture_inputs(stamp_reply))
    @blame_host()
    def test_resume_accepts_what_capture_accepted(self):
        output, cell = self.root / "diagnostic", Early("ws-opus", "nat-rebind")
        grades = []

        def grade(source, work, destination):
            grades.append(cell)
            fixture_grade(source, work, destination)

        with (patch.object(run, "voice_matrix", return_value=[cell]), graded_by(grade),
              patch.object(VoiceRow, "executable", self.fixture(stay=True, seconds=1.5))):
            run.run_voice(output, seeds=[1])
            run.run_voice(output, seeds=[1], resume=True)
            self.assertEqual(len(grades), 1)
