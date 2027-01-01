"""Voice runner integrity tests with real, unscored socket endpoints."""

import json
import os
import shlex
import subprocess
import sys
import tempfile
import threading
import time
import tomllib
import unittest
from contextlib import contextmanager, nullcontext
from functools import wraps
from pathlib import Path
from unittest.mock import MagicMock, patch

import numpy as np

from . import batch, host, netns, stamped, supervisor
from .common import MOQ_REV
from .testing import Folder, host_log, on_linux, receipts
from .voice import bundle, matrix, network, run
from .voice.bundle import clean, index
from .voice.contract import merge_roles, verify_adapter, verify_detection, verify_flows, verify_silence, verify_synthesis, verify_uplink_log
from .voice.presentation import present
from .voice.impairment import unsent_share, verify_impairment, verify_rebind as verify_kernel_rebind
from .voice.matrix import VOICE_SEEDS, VoiceCell, latency_budget, scenario_policy, voice_matrix
from grader.perceptual import AECMOS_MODEL, DNSMOS_MODEL
from grader.audio import RATE, STEP, VOICE_PILOT, pilot, read_wav, write_wav
from grader.stamp import VOICE_MANIFEST
from grader.voice import registry
from grader.voice.model import ASR_MODEL_SHA256
from grader.voice.normalize import TEXT_NORMALIZER_VERSION
from grader.voice.recovery import graded_outages, unrecovered
from grader.voice.report import EPOCH, SCHEMA_VERSION

# How a browser caller reports the device that played the reply.
SPEAKER = {"audio_output_ms": 30}
ROOM = {"device": "room"}
FIXTURE = Path(__file__).resolve().parent / "fixtures" / "voice"


def good_report(scenario="clean"):
    paired = dict(speech_coverage_pct=100, audio_coverage_pct=100, silence_pct=0, underruns=0,
                  clicks=2, buzz_ms=0, clipped_samples=4, true_peak_dbtp=0.1, loudness_lufs=-23,
                  dnsmos_sig=3.7, dnsmos_bak=4.1, dnsmos_ovr=3.4)
    report = dict(suite="voice", schema_version=SCHEMA_VERSION, dnsmos_model_sha256=DNSMOS_MODEL[1], epoch=EPOCH,
                  scenario=scenario, text_normalizer_version=TEXT_NORMALIZER_VERSION,
                  asr_model_sha256=ASR_MODEL_SHA256, corpus_manifest_sha256=VOICE_MANIFEST[1],
                  uplink=dict(paired, wer=0, entity_accuracy_pct=100, end_of_turn_ms=60, speech_arrived_ms=60, trailing_lost_ms=0),
                  downlink=dict(paired, visqol_mos=4.6))
    if SCHEMA_VERSION >= 21 and scenario != "aec":
        report["downlink"].update(ttfa_ms=100, added_delay_ms=0)
    if scenario == "aec":
        report["aecmos_model_sha256"] = AECMOS_MODEL[1]
        report["aec"] = dict(aecmos_echo=4, aecmos_deg=4, erle_db=30, false_barge_in_rate_pct=0,
                             double_talk_wer=0, entity_accuracy_pct=100, speech_coverage_pct=100)
    return report


def fixture_inputs(stamp):
    """Give each synthetic capture its own uncached corpus."""
    @contextmanager
    def inputs(cache):
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "voice-input"
            stamp(cache, source)
            yield source
    return inputs


def stamp_reply(cache, source):
    """Give each role a distinct clip and the AEC caller a unit impulse."""
    stamp_reply.cache = cache
    source.mkdir()
    (source / "corpus.json").write_text(json.dumps(VOICE_PILOT))
    write_wav(source / f"{matrix.POLICY['uplink_asset_id']}.wav", 2000 + pilot(2 * RATE, VOICE_PILOT))
    write_wav(source / f"{matrix.POLICY['downlink_asset_id']}.wav", 1000 + pilot(RATE, VOICE_PILOT))
    rir = np.zeros(480, "i2")
    rir[0] = 32767
    write_wav(source / f"{matrix.AEC['rir_asset_id']}.wav", rir)


def fixture_grade(source, work, destination):
    # Exercise the production transport and bundler without ASR or a corpus download.
    caller, agent = [(work / role / role).read_text() for role in ("caller", "agent")]
    if len({caller, agent, os.readlink("/proc/self/ns/net")}) != 3:
        raise AssertionError("endpoints share a network namespace")
    grade_evidence(source, work, destination)


def grade_evidence(source, work, destination):
    """Use the pinned caller grid and the test reply's actual hand-off duration."""
    destination.mkdir(parents=True)
    report = good_report(json.loads((work / "metadata.json").read_text())["scenario"])
    report["uplink"].update(hypothesis="hello", intelligible_turn_pct=100)
    kind = scenario_policy(report["scenario"])["kind"]
    if kind == "nat-rebind":
        report["uplink"].update(rebind_wer=0, rebind_words_lost=0)
    if kind != "aec":
        report["downlink"].update(ttfa_ms=60, latency_ms=dict(p50=60, p95=60, p99=60))
    outage = graded_outages(report["scenario"]) and unrecovered(
        *(json.loads((work / name).read_text()) for name in ("backend.json", "adapter.json")))
    if outage:
        report["downlink"].update(speech_coverage_pct=0, audio_coverage_pct=0, silence_pct=100,
                                  ttfa_ms=None, latency_ms=None, added_delay_ms=None, visqol_mos=None)
    report["entities"] = []
    (destination / "report.json").write_text(json.dumps(report))
    transcript = {key: report[key] for key in ("entities", "text_normalizer_version", "asr_model_sha256", "corpus_manifest_sha256")}
    (destination / "transcript.json").write_text(json.dumps(dict(transcript, reference="hello", hypothesis="hello")))
    reply = source / f"{matrix.POLICY['downlink_asset_id']}.wav"
    reply_ticks = len(read_wav(reply)) // STEP if reply.exists() else bundle.CALLER_TICKS
    for name, ticks in (("voice", bundle.CALLER_TICKS), ("reply", reply_ticks)):
        matched = not (outage and name == "reply")
        latency = None if not matched or name == "reply" and report["scenario"] == "aec" else 60
        with (destination / f"{name}-timeline.jsonl").open("w") as stream:
            for tick in range(ticks):
                print(json.dumps(dict(suite="voice", epoch=EPOCH, schema_version=SCHEMA_VERSION,
                                      sample_10ms=tick, matched=matched, latency_ms=latency)), file=stream)
    for name in ("conversation.wav", "reply.wav"):
        (destination / name).write_bytes(b"test-only")


def graded_by(grade):
    """Grade in this process instead."""
    return patch.object(batch, "grade", lambda grader, captures, *, voice_workers: [grade(*capture) for capture in captures])


# The longest wait of the call each thread is recording.
recording = threading.local()


def idle_sample(waits):
    """Keep the real process evidence, but do not void the call for other work on this host."""
    current = host.sample(waits)
    wait_ms = current["max_wait"]["wait_ms"]
    recording.wait_ms = max(getattr(recording, "wait_ms", 0), wait_ms)
    return {**current, "cpu_s": 0, "idle_s": current["time_ns"] / 1e9, "max_wait": dict(wait_ms=0),
            "ignored_wait_ms": wait_ms}


@contextmanager
def blame_host(calls=None):
    """Name the host when a check has failed on a call that waited too long for a core.

    The check still fails, and a passing one still passes. `calls` holds the evidence folders the
    check read. Without it, judge the call that this thread records inside the block.
    """
    recording.wait_ms = 0
    try:
        yield
    except Exception as error:
        wait_ms = recording.wait_ms if calls is None else max((
            json.loads(line)["ignored_wait_ms"] for call in calls
            for line in (call / "host.jsonl").read_text().splitlines()), default=0)
        if wait_ms <= host.MAX_WAIT_MS:
            raise
        reason = (f"contended host: the call waited {wait_ms:.0f} ms for a core, and a benchmark run allows "
                  f"{host.MAX_WAIT_MS}. This failure may not be the adapter's.")
        if isinstance(error, AssertionError):
            raise AssertionError(reason) from error
        error.add_note(reason)
        raise


def judged(test):
    """Blame the host for a failed test, given the folders it adds to `self.calls`."""
    @wraps(test)
    def wrapper(self):
        self.calls = []
        with blame_host(self.calls):
            test(self)
    return wrapper


class Isolated(Folder):
    def fixture(self, **options):
        """Configure just this test executable without passing through the ambient environment."""
        folder = self.enterContext(tempfile.TemporaryDirectory())
        script = Path(folder) / "run"
        command = shlex.join([str(FIXTURE), "--fixture", json.dumps(options)])
        script.write_text(f'#!/bin/sh\nexec {command} "$@"\n')
        script.chmod(0o755)
        return script

    def assert_processes(self, folder):
        """Join the inner role IDs (including the live relay or SFU) to one outer snapshot."""
        pids = json.loads((folder / "backend.json").read_text())["pids"]
        self.assertEqual(set(pids), {"caller", "agent"})
        manifest = json.loads((folder / "adapter.json").read_text())
        if manifest["topology"] in ("relay", "sfu"):
            pids["server"] = manifest["agent"]["server_pid"]
        self.assertEqual(len(set(pids.values())), len(pids))
        for line in (folder / "host.jsonl").read_text().splitlines():
            processes = json.loads(line)["processes"]
            outer = {p["ns_pid"]: p["pid"] for p in processes}
            if set(pids.values()) <= outer.keys():
                parents = {p["pid"]: p["ppid"] for p in processes}
                for role, pid in pids.items():
                    parent = outer[pids["agent"]] if role == "server" else outer[1]
                    child = outer[pid]
                    while child != parent:
                        child = parents[child]
                return
        self.fail(f"no host sample included {pids}")

    def setUp(self):
        super().setUp()
        # Fixture runs publish no scores, so they neither need an idle host nor
        # may hold the lock that excludes real benchmarks and other checkouts.
        lock = tempfile.NamedTemporaryFile()
        self.addCleanup(lock.close)
        for target, name, value in ((host, "LOCK", Path(lock.name)), (run, "sample", idle_sample)):
            patcher = patch.object(target, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)


class VoiceRunner(Isolated):
    def test_build_voice(self):
        from .build_test_helpers import script
        from .voice import run as voice
        from .voice.matrix import VoiceRow
        program, stamp = self.root / "adapter/run", script(self.root / "stamp", f"echo stamp >> {self.root}/log; exit 1")
        with patch.object(VoiceRow, "executable", program), patch.object(voice, "voice_inputs", lambda *_: subprocess.run([stamp], check=True)):
            for status, expected in ((0, ["build", "stamp"]), (1, ["build"])):
                log = self.root / "log"
                log.write_text("")
                script(program.with_name("build"), f"echo build >> {log}; exit {status}")
                with self.subTest(status=status):
                    with self.assertRaises(subprocess.CalledProcessError):
                        voice.run_voice(self.root / "output")
                    self.assertEqual(log.read_text().split(), expected)
    def test_repeatable_voice_selectors(self):
        argv = ["voice", str(self.root / "out"), "--adapter", "moq-js-direct", "--adapter", "ws-opus",
                "--profile", "nat-rebind", "--profile", "aec", "--profile", "nat-rebind", "--seed", "1"]
        with (patch.object(sys, "argv", argv), patch.object(run, "check_support"), patch.object(run, "model_dir"),
              patch.object(run.perceptual, "prefetch") as prefetch, patch.object(run, "build") as build,
              patch.object(run, "voice_inputs", fixture_inputs(stamp_reply)), patch.object(run, "measure") as measure):
            run.main()
        prefetch.assert_called_once_with(None, aec=True)
        build.assert_called_once()
        measure.assert_called_once()
        self.assertIsNotNone(measure.call_args.kwargs["diagnostic"])
        self.assertCountEqual(list(measure.call_args.args[1]),
                              [(VoiceCell(name, profile), 1) for name in ("moq-js-direct", "ws-opus")
                               for profile in ("clean", "nat-rebind")] + [(VoiceCell("moq-js-direct", "aec"), 1)])

    @on_linux
    @patch.object(run, "voice_inputs", fixture_inputs(stamp_reply))
    @patch.object(matrix.VoiceRow, "executable", FIXTURE)
    @graded_by(fixture_grade)
    def test_resume_rechecks_contention_with_matching_receipts(self):
        output = self.root / "diagnostic"
        cell = VoiceCell("ws-opus", "clean")
        args = dict(adapter=cell.adapter, profile=cell.profile, seeds=[1])
        run.run_voice(output, **args)
        path = output / cell.path / "1"
        receipt = path / ".verified.json"
        saved = json.loads(receipt.read_text())
        with patch.object(run, "measure") as measure:
            run.run_voice(output, resume=True, **args)
            measure.assert_not_called()
            for log in (host_log(idle=0), host_log(wait=host.MAX_WAIT_MS + 1)):
                (path / "host.jsonl").write_text(log)
                receipt.write_text(json.dumps(dict(saved, evidence=bundle.fingerprint(path))))
                run.run_voice(output, resume=True, **args)
                measure.assert_called_once()
                self.assertEqual(list(measure.call_args.args[1]), [(cell, 1)])
                measure.reset_mock()

    def test_voice_cache_checks_wavs_and_corpus_on_each_hit(self):
        def build(cache, source):
            source.mkdir()
            for _, name in stamped.stamp.VOICE_ROLES.values():
                (source / name).write_text(name)
            (source / "corpus.json").write_text("{}")

        with patch.object(stamped.stamp, "stamp_voice_from_cache", side_effect=build) as stamp:
            with run.voice_inputs(self.root) as entry:
                self.assertTrue(all(file.stat().st_mode & 0o777 == 0o444 for file in entry.iterdir()))
            with run.voice_inputs(self.root) as hit:
                self.assertEqual(hit, entry)
            stamp.assert_called_once()
            for name in ("caller-turn-01.wav", "rir-large-room.wav", "corpus.json"):
                file = entry / name
                original = file.read_bytes()
                file.chmod(0o644)
                file.write_bytes(b"x" * len(original))
                file.chmod(0o444)
                with self.assertRaisesRegex(ValueError, "SHA-256"), run.voice_inputs(self.root):
                    self.fail("accepted tampered Voice input")
                self.assertFalse(entry.exists())
                with run.voice_inputs(self.root) as fresh:
                    self.assertEqual((fresh / name).read_bytes(), original)
            self.assertEqual(stamp.call_count, 4)
            # Rehearsing another pilot must leave the active fixture reusable.
            entries = {entry}
            for key in ("pilot_chip_samples", "pilot_seed"):
                other = {**matrix.POLICY, key: matrix.POLICY.get(key, VOICE_PILOT[key]) + 2}
                with patch.object(stamped.registry, "policy", return_value=other), run.voice_inputs(self.root) as rehearsal:
                    entries.add(rehearsal)
            self.assertEqual(len(entries), 3)
            # Spelling out the default pilot is the same fixture.
            explicit = {**{key: VOICE_PILOT[key] for key in ("pilot_chip_samples", "pilot_seed")}, **matrix.POLICY}
            with patch.object(stamped.registry, "policy", return_value=explicit), run.voice_inputs(self.root) as hit:
                self.assertEqual(hit, entry)
            with run.voice_inputs(self.root) as hit:
                self.assertEqual(hit, entry)
            self.assertEqual(stamp.call_count, 6)

    def test_voice_row_capabilities(self):
        rows = matrix.VOICE_ROWS
        for name, row in rows.items():
            self.assertEqual(name, row.name)
            self.assertTrue(os.access(row.executable, os.X_OK))
        self.assertEqual({name for name, row in rows.items() if row.can_floor_min},
                         {"webrtc-pion-p2p", "webrtc-chrome-tuned"})
        self.assertEqual({name for name, row in rows.items() if row.can_cap_max and not row.budgeted}, set())
        self.assertEqual({name for name, row in rows.items() if row.budgeted},
                         {"moq-native-direct", "moq-native-relay", "moq-js-direct", "moq-js-relay"})

    def test_epoch_profiles_and_seeds(self):
        cells = list(voice_matrix())
        expected = (207, 32) if registry.SELECTED.number >= 4 else (187, 30)
        self.assertEqual((len(cells), len(matrix.voice_profiles())), expected)
        self.assertFalse(any(name.startswith("cellular-") for name in matrix.voice_profiles()))
        self.assertEqual(VOICE_SEEDS, (1, 2, 3))
        self.assertIn("nat-rebind", {cell.profile for cell in cells})
        for cell in cells:
            self.assertIn("seed = 3", cell.profile_text(3))
        # Every caller test runs at the same three limits, which change nothing else. The limit does not cover replies.
        default_limit = 1000 if registry.SELECTED.number >= 4 else 750
        limits = (100, 5000) if registry.SELECTED.number >= 4 else (150, 3000)
        self.assertEqual(matrix.VOICE_DEFAULT_LATENCY_MS, default_limit)
        tests = {name for name in matrix.POLICY["scenarios"] if name != "aec" and not name.startswith("tts-")}
        self.assertEqual(tests, {"clean", "nat-rebind", *(f"blackout-{ms}-{at}" for ms in (500, 1500) for at in ("mid", "end")),
                                 *(f"cold-connect-{rtt}" for rtt in (20, 80, 200))})
        sweep = {f"{name}-max-{limit}": (name, limit) for name in tests for limit in limits}
        self.assertEqual(set(matrix.voice_profiles()), {*matrix.POLICY["scenarios"], *sweep})
        for name, (default, limit) in sweep.items():
            self.assertEqual(latency_budget(scenario_policy(default)), default_limit)
            self.assertEqual(scenario_policy(name), {**scenario_policy(default), "max_latency_ms": limit})
            self.assertEqual(VoiceCell("moq-js-direct", name).profile_text(1), VoiceCell("moq-js-direct", default).profile_text(1).replace(default, name))

    def test_profiles_time_their_steps_from_the_policy(self):
        def steps(name, way="up"):
            return tomllib.loads(VoiceCell("ws-opus", name).profile_text(2))[way].get("steps", [])

        dropout = lambda start, end: [dict(at=start, bits_per_second=1_000_000, loss=1.0), dict(at=end, bits_per_second=1_000_000, loss=0.0)]
        end, stop = ("5.65s", "6.15s") if registry.SELECTED.number >= 4 else ("5.5s", "6s")
        self.assertEqual(steps("blackout-500-end"), dropout(end, stop))
        long_tts = "tts-blackout-1500-mid" if registry.SELECTED.number >= 4 else "tts-blackout-2000"
        self.assertEqual(steps(long_tts, "down"), dropout("0.5s", "2s" if registry.SELECTED.number >= 4 else "2.5s"))
        for name in matrix.voice_profiles():
            policy = scenario_policy(name)
            if "blackout_ms" in policy:
                reverse = "up" if policy["direction"] == "down" else "down"
                self.assertEqual(steps(name, reverse), [dict(at=step["at"], loss=step["loss"])
                                                        for step in steps(name, policy["direction"])])
        self.assertEqual(steps("nat-rebind"), [dict(at="5s", rebind=True)])
        self.assertEqual(steps("nat-rebind", "down"), [])
        self.assertEqual(tomllib.loads(VoiceCell("ws-opus", "clean").profile_text(2)),
                         dict(name="clean", seed=2, shared=True, up=dict(delay="1ms"), down=dict(delay="1ms")))
        both = {**scenario_policy("nat-rebind"), "up": dict(delay="30ms", steps=[dict(at="1s", rebind=True)])}
        with patch.dict(matrix.POLICY["scenarios"], {"nat-rebind": both}), self.assertRaisesRegex(ValueError, "both lists and derives"):
            steps("nat-rebind")

    def test_nat_rebind_recovery_window(self):
        for number in (1, 3):
            self.assertNotIn("recovery_timeout_ms", registry.policy(registry.EPOCHS[number]))
        self.assertEqual(registry.policy(registry.EPOCHS[4])["recovery_timeout_ms"], 8000)

    def test_only_epoch_4_moves_each_seed(self):
        def starts(name, way):
            return [[step["at"] for step in tomllib.loads(VoiceCell("ws-opus", name).profile_text(seed))[way]["steps"]] for seed in VOICE_SEEDS]

        for number in (1, 3):
            policy = registry.policy(registry.EPOCHS[number])
            self.assertFalse({*matrix.BLACKOUT_OFFSETS.values()} & policy.keys())
            with patch.object(matrix, "POLICY", policy):
                for name in policy["scenarios"]:
                    self.assertEqual(scenario_policy(name), policy["scenarios"][name])
                    texts = {VoiceCell("ws-opus", name).profile_text(seed).replace(f"seed = {seed}", "") for seed in VOICE_SEEDS}
                    self.assertEqual(len(texts), 1, name)
        with patch.object(matrix, "POLICY", registry.policy(registry.EPOCHS[4])):
            matrix.validate_profiles()
            for way in ("up", "down"):
                self.assertEqual(starts("blackout-500-mid", way), [["2.5s", "3s"], ["2.65s", "3.15s"], ["2.85s", "3.35s"]])
                self.assertEqual(starts("tts-blackout-1500-mid", way), [["0.35s", "1.85s"], ["0.5s", "2s"], ["0.6s", "2.1s"]])
                self.assertEqual(starts("tts-blackout-1500-start", way), [["0s", "1.5s"]] * 3)
            self.assertEqual((len(matrix.voice_profiles()), len(list(voice_matrix()))), (32, 207))
            self.assertEqual(scenario_policy("tts-blackout-500-start")["start_offsets_ms"], [0, 0, 0])
            for key in matrix.BLACKOUT_OFFSETS.values():
                for bad in ([], [0, 150], [0, 150, 150], [0, 1.5, 2], 0):
                    with (self.subTest(key=key, bad=bad), patch.dict(matrix.POLICY, {key: bad}),
                          self.assertRaisesRegex(ValueError, f"{key} must give every seed")):
                        matrix.validate_profiles()
            with patch.dict(matrix.POLICY, tts_blackout_after_ttfa_offsets_ms=[-501, 0, 1]), self.assertRaisesRegex(ValueError, "before its anchor"):
                matrix.validate_profiles()
            key, start = "tts_blackout_after_ttfa_offsets_ms", matrix.POLICY["scenarios"]["tts-blackout-500-start"]
            inherits = {name: value for name, value in start.items() if name != key}
            for change, reason in ((inherits, "before its anchor"), (start | {key: [0, 0]}, f"{key} must give every seed"),
                                   (start | {key: [0, 0, 0.5]}, f"{key} must give every seed"), (start | dict(blackout_ms=0), "must be positive")):
                with (self.subTest(reason=reason), patch.dict(matrix.POLICY["scenarios"], {"tts-blackout-500-start": change}),
                      self.assertRaisesRegex(ValueError, reason)):
                    matrix.validate_profiles()

    def test_blackout_is_checked_against_the_policy_not_the_profile(self):
        anchor, path = 1234.56789, self.root / "backend.json"
        (self.root / "profile.toml").write_text("edited to match the evidence below")

        def verify(name, seed, moved=0, **change):
            policy = scenario_policy(name)
            at = policy.get("start_ms", policy.get("after_ttfa_ms")) + policy["start_offsets_ms"][seed - 1] + moved
            began = anchor + at / 1000 * 1000 + 3
            phases = [dict(phase=0, at_s=at / 1000, scheduled_ms=anchor + at / 1000 * 1000, timestamp_ms=began),
                      dict(phase=1, at_s=(at + policy["blackout_ms"]) / 1000, scheduled_ms=began + policy["blackout_ms"],
                           timestamp_ms=began + policy["blackout_ms"] + 3)]
            for phase, loss in zip(phases, (1, 0)):
                phase.update(counter=250, loss_by_direction=dict(up=loss, down=loss))
            phases[1].update(change.pop("restored", {}))
            counters = dict(tx_bytes=250, qdisc=dict(kind="netem", bytes=250, options=dict(seed=seed)))
            path.write_text(json.dumps(dict(
                backend="linux-netem", profile=name, seed=seed, pids=dict(caller=2, agent=3), verify=True, exit_code=0,
                veth=dict(up_bytes=250, down_bytes=250), raw=dict(up=counters, down=counters), phase_evidence=phases) | dict(anchor_ms=anchor) | change))
            return verify_impairment(path, direction=policy["direction"], encoded_bytes=500, profile=name, seed=seed)

        with patch.object(matrix, "POLICY", registry.policy(registry.EPOCHS[4])):
            for name in ("blackout-500-end", "tts-blackout-1500-mid", "tts-blackout-1500-start"):
                offsets = scenario_policy(name)["start_offsets_ms"]
                for seed in VOICE_SEEDS:
                    self.assertTrue(verify(name, seed).byte_floor)
                    # Every other seed's schedule, and one a millisecond off, is consistent with itself and still wrong.
                    for moved in (1, *(other - offsets[seed - 1] for other in offsets if other != offsets[seed - 1])):
                        with self.subTest(name=name, seed=seed, moved=moved), self.assertRaisesRegex(ValueError, "not where the policy puts"):
                            verify(name, seed, moved)
                for bad in (dict(restored=dict(scheduled_ms=0)), dict(restored=dict(at_s=9)), dict(anchor_ms=anchor + 1), dict(anchor_ms=None)):
                    with self.subTest(name=name, bad=bad), self.assertRaises(ValueError):
                        verify(name, 2, **bad)

    def test_nothing_is_measured_twice(self):
        # A stack that ignores the budget would repeat its default cell at every other one.
        rows = {}
        for cell in voice_matrix():
            rows.setdefault(cell.adapter, set()).add(cell.profile)
        swept = {name for name in matrix.voice_profiles() if "max_latency_ms" in scenario_policy(name)}
        for name, profiles in rows.items():
            self.assertEqual(profiles & swept, set() if not matrix.VOICE_ROWS[name].budgeted else swept, name)
            self.assertLessEqual({"blackout-500-mid", "blackout-1500-mid", "blackout-1500-end"}, profiles)
        duplicate = 1000 if registry.SELECTED.number >= 4 else 750
        with patch.object(matrix, "VOICE_SWEPT_LATENCY_MS", (duplicate, 750)), self.assertRaisesRegex(ValueError, rf"repeats another: .*-max-{duplicate}"):
            matrix.validate_profiles()
        short_tts = "tts-blackout-500-mid" if registry.SELECTED.number >= 4 else "tts-blackout-500"
        copy = {**matrix.POLICY["scenarios"], "tts-blackout-501": scenario_policy(short_tts)}
        with patch.dict(matrix.POLICY, scenarios=copy), self.assertRaisesRegex(ValueError, "repeats another: tts-blackout-501"):
            matrix.validate_profiles()

    def test_clean_and_publication(self):
        clean(good_report())
        for side, key, value in (("uplink", "speech_coverage_pct", 97), ("uplink", "wer", 0.9), ("uplink", "entity_accuracy_pct", 45),
                                 ("uplink", "silence_pct", 2.1), ("downlink", "speech_coverage_pct", 97), ("downlink", "silence_pct", 2.1),
                                 ("downlink", "visqol_mos", 4.3), ("downlink", "visqol_mos", None)):
            report = good_report()
            report[side][key] = value
            with self.subTest(side=side, key=key), self.assertRaises(ValueError):
                clean(report)
        # Dropping the pilot in a pause loses no speech.
        report = good_report()
        report["uplink"]["audio_coverage_pct"] = 80
        clean(report)
        report = good_report()
        report["epoch"] = EPOCH + 1
        with self.assertRaises(ValueError):
            clean(report)
        with self.assertRaisesRegex(ValueError, "incomplete"):
            index(self.root, {})

    @on_linux
    @patch.object(run, "voice_inputs", fixture_inputs(stamp_reply))
    @patch.object(matrix.VoiceRow, "executable", FIXTURE)
    @graded_by(fixture_grade)
    def test_first_voice_seed_pins_versions_across_capture_and_resume(self):
        output = self.root / "diagnostic"
        cell = VoiceCell("moq-native-direct", "clean")

        def capture(row, latency, source, work, *, real=run.capture, **options):
            return real(row, latency, source, work, **options)

        real_record = run.record
        calls = []

        def record(*args, **kwargs):
            pins = real_record(*args, **kwargs)
            calls.append(args[1])
            if len(calls) > 1:
                pins = {**pins, "agent.moq": f"drift-{args[1]}"}
            return pins

        with patch.object(run, "capture", capture), patch.object(run, "record", record):
            for resume in (False, True):
                with self.subTest(resume=resume), self.assertRaisesRegex(ValueError, "changed versions"):
                    run.run_voice(output, adapter=cell.adapter, profile=cell.profile, max_latency_ms=800, resume=resume)
                self.assertEqual(list((output / cell.path).iterdir()), [output / cell.path / "1"])
        # Reusing the first seed also requires rechecking its non-default latency.
        self.assertEqual(calls, [1, 2, 2])

    @on_linux
    @patch.object(run, "voice_inputs", fixture_inputs(stamp_reply))
    @graded_by(fixture_grade)
    def test_run_voice_media_paths(self):
        # host.monitor takes one snapshot per second. Run two periods of real
        # traffic so one snapshot falls inside both endpoints' lifetimes.
        self.enterContext(patch.object(matrix.VoiceRow, "executable", self.fixture(seconds=2)))
        for name in ("ws-opus", "moq-native-direct", "moq-js-direct"):
            with self.subTest(name=name), blame_host():
                output = self.root / name
                cache = self.root / "cache"
                run.run_voice(output, adapter=name, profile="clean", cache=cache)
                self.assertEqual(stamp_reply.cache, cache)
                self.assertFalse((output / "index.json").exists())
                cell = VoiceCell(name, "clean")
                for seed in VOICE_SEEDS:
                    folder = output / cell.path / str(seed)
                    self.assert_processes(folder)
                    report = json.loads((folder / "impairment.report.json").read_text())
                    self.assertEqual(report["seed"], seed)
                    self.assertGreater(report["media_bytes"], 0)
                    self.assertTrue(report["byte_floor"])
                    raw = report["raw"]
                    self.assertEqual(raw["exit_code"], 0)
                    self.assertTrue(raw["endpoint"].startswith("10.231.0.2:"))
                    self.assertEqual(report["backend"], "linux-netem")
                    self.assertEqual(raw["endpoint"], raw["target"])
                    for direction in ("up", "down"):
                        self.assertGreaterEqual(raw["raw"][direction]["qdisc"]["bytes"], report["media_bytes"])
                    samples = [json.loads(line) for line in (folder / "wire_bytes_series.jsonl").read_text().splitlines()]
                    self.assertGreater(len(samples), 1)
                    for first, second in zip(samples, samples[1:]):
                        self.assertLess(first["timestamp_ms"], second["timestamp_ms"])
                        for key in ("up_bytes", "down_bytes"):
                            self.assertLessEqual(first[key], second[key])
                    for key in ("up_bytes", "down_bytes"):
                        self.assertGreaterEqual(samples[-1][key] - samples[0][key], report["media_bytes"])
                path = folder / "adapter.json"
                data = json.loads(path.read_text())
                row = matrix.VOICE_ROWS[name]
                options = dict(mode="sender", max_latency_ms=matrix.VOICE_DEFAULT_LATENCY_MS,
                               expected_interface="veth-c", epoch=registry.SELECTED.number)
                verify_adapter(path, row, **options)
                for field, bad, error in (("codec", "pcm16", "codec"), ("max_latency_ms", 0, "caller.max_latency_ms"),
                                          ("media_interface", "veth-fake", "media_interface"),
                                          ("hop", {**data["hop"], "local": "127.0.0.1:9"}, "endpoint")):
                    wrong = self.root / "wrong.json"
                    wrong.write_text(json.dumps({**data, field: bad}))
                    with self.subTest(field=field), self.assertRaisesRegex(ValueError, f"field={error} "):
                        verify_adapter(wrong, row, **options)

    def adapter(self, name, **update):
        row = matrix.VOICE_ROWS[name]
        mode = "voip" if name in ("ws-opus", "webrtc-pion-p2p") else None
        endpoint = dict(topology=row.topology, codec=row.codec, negotiated_codec=row.codec,
                        sample_rate_hz=24000 if row.codec == "pcm16" else 48000, channels=1, bitrate_bps=32000, min_latency_ms=None, max_latency_ms=750 if row.can_cap_max else None,
                        buffer_wait_ms=[30, 80.5], opus_mode=mode, encoder_backend="fixture", decoder_backend="fixture")
        versions = {f"{role}.{key}": MOQ_REV if key in ("moq", "moq-relay") else "1.0.0"
                    for role, components in (("caller", row.caller_components), ("agent", row.agent_components))
                    for key in components}
        data = {
            **endpoint, "agent": dict(endpoint, peer_history=["10.231.0.1:1"]), "mode": "sender", "adapter": name,
            "transport": row.transport,
            "encoded_bytes": {"up": 100, "down": 100}, "versions": versions,
            "aec_mode": "none", "media_interface": "veth-c",
            "hop": {"local": "10.231.0.1:1", "remote": "10.231.0.2:2"},
        }
        if row.topology in ("relay", "sfu"):
            data["agent"]["server_pid"] = 4
        if row.transport == "webtransport":
            data["playout"] = dict(speaker_withdrawn_ms=0)
        if row.transport == "webrtc-udp":
            for side in (data, data["agent"]):
                side["sdp_features"] = dict.fromkeys(("red", "inband_fec", "dred", "audio_nack"), True)
                if name == "webrtc-chrome-tuned":
                    side["red_media"] = dict(media_packets=100, redundant_packets=50, redundant_blocks=50,
                                             padding_packets=200, malformed_packets=0)
        if row.topology == "sfu":
            data["signaling"] = [dict(local=None, remote="10.231.0.2:7880", monotonic_ms=0)]
        if row.topology == "p2p":
            data["signaling"] = [dict(local="10.231.0.1:3", remote="10.231.0.2:2", monotonic_ms=0)]
            data["agent"]["signaling"] = [dict(local="10.231.0.2:2", remote="10.231.0.1:3", monotonic_ms=1)]
        return data | update

    def verify(self, data, **kwargs):
        path = self.root / "adapter.json"
        path.write_text(json.dumps(data))
        return verify_adapter(path, matrix.VOICE_ROWS[data["adapter"]], mode="sender", max_latency_ms=750, **kwargs)

    def test_webtransport_hedge_cannot_supply_the_hop_or_byte_floor(self):
        data = self.adapter("moq-js-direct")
        row = matrix.VOICE_ROWS[data["adapter"]]
        selected = dict(data["hop"], protocol="udp", interface="veth-c", up=50, down=5)
        lost = dict(selected, local="10.231.0.1:9", up=20, down=10)
        backend = dict(endpoint=selected["remote"], flows=[lost, selected], rebinds=0)
        def check():
            verify_flows(self.verify(data), backend, row, scenario_policy("clean"))
        check()
        with patch.dict(selected, up=49), self.assertRaisesRegex(ValueError, "byte floor"):
            check()
        with patch.dict(selected, up=20), self.assertRaisesRegex(ValueError, "ambiguous"):
            check()
        with patch.dict(data["hop"], local=lost["local"]), patch.dict(data["agent"], peer_history=[lost["local"]]):
            with self.assertRaisesRegex(ValueError, "stack and kernel disagree"):
                check()

    def test_webrtc_signaling_sockets(self):
        data = self.adapter("webrtc-chrome-default")
        self.verify(data, expected_remote="10.231.0.2:2")
        for side in (data, data["agent"]):
            sockets = side.pop("signaling")
            with self.assertRaisesRegex(ValueError, "signaling"):
                self.verify(data)
            for bad in ([], [None], {}, [dict(remote="10.231.0.2:2", monotonic_ms=0)]):
                side["signaling"] = bad
                with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, "signaling"):
                    self.verify(data)
            side["signaling"] = sockets
            for key, bad in (("local", None), ("local", "10.231.0.1:65536"), ("remote", "127.0.0.1:2"),
                             ("remote", "10.231.0.4:2"), ("remote", "10.231.0.2:0"), ("remote", "10.231.0.2:4"),
                             *(("monotonic_ms", x) for x in (None, False, -1, float("inf"), float("nan")))):
                side["signaling"] = [*sockets, dict(sockets[0], **{key: bad})]
                with self.subTest(key=key, bad=bad), self.assertRaisesRegex(ValueError, "signaling"):
                    self.verify(data)
            side["signaling"] = sockets

    def test_diagnostic_accepts_active_local_moq_revision_only(self):
        data = self.adapter("moq-native-direct", max_latency_ms=750)
        data["agent"] = {**data["agent"], "max_latency_ms": 750}
        data["versions"] = {"caller.moq": "unpinned", "agent.moq": "unpinned"}
        with patch.dict(os.environ, {"BENCH_MOQ_REVISION": "unpinned"}):
            with self.assertRaisesRegex(ValueError, "moq|pin"):
                self.verify(data)
            self.verify(data, diagnostic=True)

    def test_diagnostic_rejects_unpinned_non_moq_component(self):
        data = self.adapter("moq-js-direct")
        data["versions"].update(dict.fromkeys(("caller.moq", "agent.moq", "caller.chromium"), "unpinned"))
        with patch.dict(os.environ, {"BENCH_MOQ_REVISION": "unpinned"}), self.assertRaisesRegex(ValueError, "invalid runtime component pin: field=versions.caller.chromium"):
            self.verify(data, diagnostic=True)

    def test_exact_component_pins_per_role(self):
        for name in matrix.VOICE_ROWS:
            data = self.adapter(name)
            self.verify(data)
            versions = data["versions"]
            for key in versions:
                with self.subTest(name=name, missing=key), self.assertRaisesRegex(ValueError, "versions"):
                    self.verify(dict(data, versions={k: v for k, v in versions.items() if k != key}))
                if key.endswith((".moq", ".moq-relay")):
                    with self.subTest(name=name, wrong=key), self.assertRaisesRegex(ValueError, "revision"):
                        self.verify(dict(data, versions=versions | {key: "0" * 40}))
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, "versions"):
                self.verify(dict(data, versions=versions | {"caller.extra": "1.0.0"}))

    def test_bilateral_software_backends_and_floors(self):
        for name in ("webrtc-chrome-tuned", "webrtc-pion-p2p"):
            for role in ("caller", "agent"):
                data = self.adapter(name)
                side = data if role == "caller" else data["agent"]
                for key in ("encoder_backend", "decoder_backend"):
                    for bad in ("  ", " UNKNOWN ", "N/A", "NVENC", "hardware", None):
                        with self.subTest(role=role, key=key, bad=bad), patch.dict(side, {key: bad}), self.assertRaisesRegex(ValueError, f"{role}.{key}"):
                            self.verify(data)
                side["min_latency_ms"] = 1
                with self.assertRaisesRegex(ValueError, f"{role}.min_latency_ms"):
                    self.verify(data)
                data["agent"]["min_latency_ms"] = data["min_latency_ms"] = 200
                side["min_latency_ms"] = 210
                with self.assertRaisesRegex(ValueError, f"{role}.min_latency_ms"):
                    self.verify(data, min_latency_ms=200)

    def test_bilateral_media_contract(self):
        """Neither endpoint can hide a wrong format, bound or fallback behind the other."""
        for name in matrix.VOICE_ROWS:
            data = self.adapter(name)
            rate, cap = data["sample_rate_hz"], data["max_latency_ms"]
            for role, side in (("caller", data), ("agent", data["agent"])):
                for key, bads in (("negotiated_codec", ("aac", None)), ("sample_rate_hz", (rate + 1, float(rate), None)),
                                  ("channels", (2, True, None)), ("bitrate_bps", (0, True, None)),
                                  ("max_latency_ms", (749, 750 if cap is None else None, 750.0)),
                                  ("fallback", (True, None)), ("renegotiated", (True, None))):
                    field = "fallback/renegotiated" if key in ("fallback", "renegotiated") else key
                    for bad in bads:
                        with (self.subTest(name=name, role=role, key=key, bad=bad), patch.dict(side, {key: bad}),
                              self.assertRaisesRegex(ValueError, f"field={role}.{field}")):
                            self.verify(data)
                    if key in side:
                        with self.subTest(name=name, role=role, missing=key), patch.dict(side), self.assertRaisesRegex(ValueError, f"field={role}.{field}"):
                            del side[key]
                            self.verify(data)

    def test_bilateral_sdp_and_red_media(self):
        data = self.adapter("webrtc-chrome-tuned")
        self.verify(data)  # Exactly half the media packets, plus padding.
        for role, side in (("caller", data), ("agent", data["agent"])):
            flags = side.pop("sdp_features")
            with self.assertRaisesRegex(ValueError, "sdp_features"):
                self.verify(data)
            side["sdp_features"] = flags
            with patch.dict(flags, audio_nack=False), self.assertRaisesRegex(ValueError, "sdp_features"):
                self.verify(data)
            proof = side.pop("red_media")
            with self.assertRaisesRegex(ValueError, f"{role}.red_media"):
                self.verify(data)
            side["red_media"] = proof
            for key, bad in (("media_packets", True), ("media_packets", 0), ("redundant_packets", 49),
                             ("redundant_packets", 101), ("redundant_blocks", 0), ("malformed_packets", 1), ("error", "failed")):
                with self.subTest(role=role, key=key), patch.dict(proof, {key: bad}), self.assertRaisesRegex(ValueError, f"{role}.red_media"):
                    self.verify(data)

    def test_first_peer_is_the_impaired_caller(self):
        data = self.adapter("ws-opus")
        for peers in (None, [], ["10.231.0.2:1"], ["10.231.0.3:1"], ["10.231.0.1:2"]):
            data["agent"]["peer_history"] = peers
            with self.subTest(peers=peers), self.assertRaisesRegex(ValueError, "peer_history"):
                self.verify(data)
        data["hop"]["local"] = "10.231.0.3:4"
        self.verify(data, require_rebind=True)
        data["hop"]["local"] = None
        with self.assertRaisesRegex(ValueError, "endpoint"):
            self.verify(data)
        data["hop"]["local"] = "10.231.0.3:4"
        data["agent"]["peer_history"] = ["10.231.0.3:4"]
        with self.assertRaisesRegex(ValueError, "peer_history"):
            self.verify(data, require_rebind=True)

    def test_webrtc_signaling_rebind(self):
        data = self.adapter("webrtc-pion-p2p")
        data["signaling"].append(dict(data["signaling"][0], local="10.231.0.3:65535", monotonic_ms=10))
        data["agent"]["signaling"].append(dict(data["agent"]["signaling"][0], remote="10.231.0.3:65535", monotonic_ms=11))
        self.verify(data, require_rebind=True, rebind_at_ms=10)
        for side in (data, data["agent"]):
            first, last = side["signaling"]
            for bad in ([first, first], [last, first], [first, dict(last, monotonic_ms=9)], [first, dict(first, monotonic_ms=10)]):
                side["signaling"] = bad
                with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, "post-rebind"):
                    self.verify(data, require_rebind=True, rebind_at_ms=10)
            side["signaling"] = [first, last]

        sfu = self.adapter("webrtc-livekit-sfu")
        first, = sfu["signaling"]
        for bad in (None, -1, float("nan"), True):
            with self.assertRaisesRegex(ValueError, "rebound_ms"):
                self.verify(sfu, require_rebind=True, rebind_at_ms=bad)
        sfu["signaling"].append(dict(first, monotonic_ms=9))
        with self.assertRaisesRegex(ValueError, "post-rebind"):
            self.verify(sfu, require_rebind=True, rebind_at_ms=10)
        sfu["signaling"].append(dict(first, monotonic_ms=10))
        self.verify(sfu, require_rebind=True, rebind_at_ms=10)
        for bad in (dict(local="10.231.0.2:1"), dict(remote="10.231.0.2:7882")):
            with self.assertRaisesRegex(ValueError, "signaling"):
                self.verify(dict(sfu, signaling=[dict(first, **bad)]))
        sfu["agent"]["signaling"] = [dict(local="10.231.0.2:7880", remote="127.0.0.1:4", monotonic_ms=1)]
        with self.assertRaisesRegex(ValueError, "signaling"):
            self.verify(sfu)

    def test_uncapped_rows_report_buffer_wait_instead_of_a_budget(self):
        endpoint = self.adapter("webrtc-chrome-tuned")["agent"]

        def verify(name, requested_min=0, **update):
            return self.verify(self.adapter(name, **update), min_latency_ms=requested_min)

        with self.assertRaisesRegex(ValueError, "server_pid"):
            verify("webrtc-livekit-sfu", agent=endpoint)
        for bad in (False, 1, "speech", "", {}, None):
            with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, "opus_mode"):
                verify("ws-opus", opus_mode=bad)
        for bad in (dict(opus_mode="voip"), dict(agent={}), dict(agent=dict(opus_mode="audio"))):
            with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, "opus_mode"):
                verify("ws-pcm16", **bad)
        verify("ws-opus", opus_mode="audio")
        for name in ("ws-opus", "webrtc-pion-p2p"):
            for bad, field in ((None, "agent"), ([], "agent"), ({}, "opus_mode"), ({"opus_mode": None}, "opus_mode")):
                with self.subTest(name=name, agent=bad), self.assertRaisesRegex(ValueError, f"field={field}"):
                    verify(name, max_latency_ms=750 if name == "webrtc-pion-p2p" else None, agent=bad)
        for name in ("webrtc-livekit-sfu", "webrtc-chrome-default", "webrtc-chrome-tuned"):
            self.assertIsNone(verify(name).max_latency_ms)
            for bad in (dict(max_latency_ms=750), dict(buffer_wait_ms=[]), dict(agent={}),
                        dict(buffer_wait_ms=[float("nan")])):
                with self.subTest(name=name, bad=bad), self.assertRaises(ValueError):
                    verify(name, **bad)
        # Tuned Chrome supports a playout floor on both endpoints, while stock Chrome/LiveKit do not.
        self.assertEqual(
            verify("webrtc-chrome-tuned", requested_min=200, min_latency_ms=200,
                   agent={**endpoint, "min_latency_ms": 200}).min_latency_ms,
            200,
        )
        for bad in (
            dict(min_latency_ms=None, agent={**endpoint, "min_latency_ms": 200}),
            dict(min_latency_ms=200, agent={**endpoint, "min_latency_ms": None}),
            dict(min_latency_ms=100, agent={**endpoint, "min_latency_ms": 200}),
            dict(min_latency_ms=200, agent={**endpoint, "min_latency_ms": 100}),
        ):
            with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, "min_latency_ms floor"):
                verify("webrtc-chrome-tuned", requested_min=200, **bad)
        with self.assertRaisesRegex(ValueError, "cannot enforce"):
            verify("webrtc-chrome-default", min_latency_ms=200)
        # TCP rows report max_latency_ms: null without requiring WebRTC jitter-buffer waits.
        for name in ("ws-opus", "ws-pcm16"):
            self.assertIsNone(verify(name, buffer_wait_ms=None, agent=dict(self.adapter(name)["agent"], buffer_wait_ms=None)).max_latency_ms)
            with self.assertRaisesRegex(ValueError, "uncapped"):
                verify(name, max_latency_ms=750)
        pion = verify("webrtc-pion-p2p", requested_min=200, min_latency_ms=200, buffer_wait_ms=None,
                      agent=dict(self.adapter("webrtc-pion-p2p")["agent"], min_latency_ms=200))
        self.assertIsNone(pion.max_latency_ms)
        for bad in (750, 749):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                verify("webrtc-pion-p2p", max_latency_ms=bad)
        with self.assertRaisesRegex(ValueError, "must not exceed"):
            run.run_voice(self.root / "inverted", adapter="webrtc-pion-p2p", profile="clean",
                          min_latency_ms=800, max_latency_ms=750)

    def test_far_lead_is_locked(self):
        lead = matrix.AEC["far_lead_ms"]
        self.assertEqual(lead, {3: 1000, 4: 1500}[registry.SELECTED.number])
        self.assertIsInstance(lead, int)
        for bad in (-1, float(lead), None):
            with self.subTest(bad=bad), patch.dict(matrix.AEC, far_lead_ms=bad), self.assertRaisesRegex(ValueError, "AEC parameters"):
                matrix.validate_profiles()

    @on_linux
    @patch.object(run, "voice_inputs", fixture_inputs(stamp_reply))
    @patch.object(matrix.VoiceRow, "executable", FIXTURE)
    @patch.object(run, "VOICE_SEEDS", (1,))
    @blame_host()
    def test_aec_runs_require_the_locked_lead(self):
        graded = []

        def record(source, work, destination):
            graded.append(json.loads((work / "metadata.json").read_text()))
            fixture_grade(source, work, destination)

        with graded_by(record):
            run.run_voice(self.root / "locked", adapter="moq-js-direct", profile="aec")
            self.assertEqual(graded[-1]["far_lead_ms"], run.AEC["far_lead_ms"])
            with patch.object(run, "AEC", {**run.AEC, "far_lead_ms": run.AEC["far_lead_ms"] - 100}), self.assertRaisesRegex(ValueError, "AEC metadata"):
                run.run_voice(self.root / "unlocked", adapter="moq-js-direct", profile="aec")

    def test_epoch_four_browser_aec_contract(self):
        def verify(data):
            self.verify(data, expected_interface="veth-c", scenario_kind="aec", epoch=4)

        legacy = self.adapter("moq-js-direct", aec_mode="browser-baseline")
        self.verify(legacy, scenario_kind="aec", epoch=3)
        with self.assertRaisesRegex(ValueError, "capture_settings"):
            verify(legacy)
        settings = dict(echoCancellation=False, noiseSuppression=False, autoGainControl=False,
                        voiceIsolation=False, channelCount=2, sampleRate=44100)
        data = self.adapter("moq-js-direct", aec_mode="off", capture_settings=settings)
        verify(data)
        for key in ("echoCancellation", "noiseSuppression", "autoGainControl"):
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, f"capture_settings.{key}"):
                verify(data | {"capture_settings": settings | {key: True}})
        for key in settings:
            missing = settings.copy()
            del missing[key]
            with self.subTest(missing=key), self.assertRaisesRegex(ValueError, f"capture_settings.{key}"):
                verify(data | {"capture_settings": missing})
        for name, mode in (("webrtc-chrome-default", "libwebrtc-aec3 echoCancellation"),
                           ("webrtc-livekit-sfu", "browser-default")):
            enabled = dict(echoCancellation=True, noiseSuppression=True, autoGainControl=True,
                           voiceIsolation=False, sampleRate=48000, channelCount=1)
            browser = self.adapter(name, aec_mode=mode, capture_settings=enabled)
            verify(browser)
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, "echoCancellation"):
                verify(browser | {"aec_mode": "off", "capture_settings": enabled | {"echoCancellation": False}})

    def present(self, name, observed=None, kind="clean", agent=None, up=(5,), down=(-40, 7), origin=5000.0, handoff=None, burst=None, received=None, lead=0, floor=None, playout=False):
        """Present a capture whose times count from the origin. Return its evidence and the reply's graded times."""
        folder = tempfile.TemporaryDirectory(dir=self.root)
        self.addCleanup(folder.cleanup)
        work = Path(folder.name)
        raw = {}
        row = matrix.VOICE_ROWS[name]
        for capture, stamps, times in (("audio.wav", "timestamps.json", up), ("downlink.wav", "downlink_timestamps.json", down)):
            role = work / ("agent" if capture == "audio.wav" else "caller")
            role.mkdir()
            write_wav(role / capture, np.zeros(960 * len(times), "i2"))
            raw[stamps] = dict(origin_ms=origin, audio=[dict(sample=960 * i, capture_ms=origin + at) for i, at in enumerate(times)])
            logs_receipts = stamps == "timestamps.json" and (not row.browser_agent if received is None else received)
            if logs_receipts and EPOCH >= 4 and not playout:
                del raw[stamps]["audio"]
            if logs_receipts:
                raw[stamps]["received"] = [dict(sample=960 * i, received_ms=origin + at - lead) for i, at in enumerate(times)]
            (role / stamps).write_text(json.dumps(raw[stamps]))
        (work / "wire_bytes_series.jsonl").write_text("".join(json.dumps(dict(timestamp_ms=at)) + "\n" for at in (4000, 4500, 6000)))
        (work / "metadata.json").write_text(json.dumps(dict(burst_origin_ms=origin if burst is None else burst)))
        manifest = dict(min_latency_ms=999, agent=dict(min_latency_ms=floor, tts_handoff_ms=[origin if handoff is None else handoff], presentation=agent), **(dict(presentation=observed) if observed else {}))
        present(row, kind, manifest, work)
        evidence, uplink, reply = (json.loads((work / item).read_text()) for item in ("presentation.json", "timestamps.json", "downlink_timestamps.json"))
        self.assertEqual(evidence["uplink"], dict(plane="agent", source="hand-off"))
        self.assertEqual(evidence["active_ms"][0], origin)
        self.assertAlmostEqual(evidence["active_ms"][1], origin + max(up[-1] + (floor or 0), down[-1] + (30 if row.presentation == "runner" else 0)) + 959 / 48)
        self.assertEqual(uplink, raw["timestamps.json"])
        self.assertEqual(evidence["downlink"].get("raw_timestamps", raw["downlink_timestamps.json"]), raw["downlink_timestamps.json"])
        self.assertEqual((reply["origin_ms"], [block["sample"] for block in reply["audio"]]), (origin, [960 * i for i in range(len(down))]))
        with self.assertRaises(FileExistsError):
            present(row, kind, manifest, work)
        self.assertEqual(json.loads((work / "downlink_timestamps.json").read_text()), reply)
        return evidence["downlink"], [block["capture_ms"] - origin for block in reply["audio"]]

    def test_agents_that_queue_speech_say_when_they_got_it(self):
        for name, row in matrix.VOICE_ROWS.items():
            with self.subTest(row=name), self.assertRaisesRegex(ValueError, "when this agent received speech"):
                self.present(name, SPEAKER if row.presentation == "browser" else None, received=row.browser_agent)

    def test_the_harness_plays_speech_to_every_agent_that_can_queue_it(self):
        """The published epoch takes an agent's own playout clock, and the next one refuses it."""
        if EPOCH < 4:
            self.present("ws-opus")
            return
        with self.assertRaisesRegex(ValueError, "leave its playout clock"):
            self.present("ws-opus", playout=True)
        # The agent's own floor moves its last sample. `present` gives the caller another.
        self.present("webrtc-pion-p2p", up=(100,), floor=60)

    def test_agents_log_only_what_their_stack_observes(self):
        for name, row in matrix.VOICE_ROWS.items():
            for log in ({"audio"}, {"received"}, {"audio", "received"}):
                wanted = {"audio"} if row.browser_agent else {"received"} if EPOCH >= 4 else {"audio", "received"}
                # Before Epoch 4 the clock's own parser refuses a missing playout clock.
                allowed = log == wanted or EPOCH < 4 and not row.browser_agent and "received" in log
                with self.subTest(row=name, log=log), nullcontext() if allowed else self.assertRaisesRegex(ValueError, "timestamps.json must"):
                    verify_uplink_log(row, dict.fromkeys(log))

    def test_every_clean_limit_is_gated(self):
        swept = [f"clean-max-{limit}" for limit in matrix.VOICE_SWEPT_LATENCY_MS]
        self.assertEqual([name for name in matrix.voice_profiles() if matrix.gated(name)], ["clean", *(swept if EPOCH >= 4 else [])])
        for name in ("clean", *swept, "blackout-500-mid"):
            cell = VoiceCell("moq-js-direct", name)
            for side, key, value in (("uplink", "wer", 0), ("uplink", "wer", 0.9), ("uplink", "speech_coverage_pct", 97), ("downlink", "silence_pct", 2.1)):
                report = good_report(name)
                report[side][key] = value
                refused = value and matrix.gated(name)
                with self.subTest(name=name, key=key, value=value), self.assertRaises(ValueError) if refused else nullcontext():
                    bundle.verify_report(report, cell)
        with self.assertRaisesRegex(ValueError, "clean capture"):
            clean(good_report("blackout-500-mid"))

    def test_every_clean_cell_runs_before_an_impaired_one(self):
        with (patch.object(run, "voice_inputs", fixture_inputs(stamp_reply)), patch.object(run, "build"),
              patch.object(run, "exclusive", nullcontext), patch.object(run, "measure") as measure):
            run.run_voice(self.root / "out", adapter="moq-js-direct", seeds=[1])
        cells = [cell for cell, _ in measure.call_args.args[1]]
        first = [cell.profile for cell in cells if measure.call_args.args[2](cell)]
        self.assertEqual(first, [name for name in matrix.voice_profiles() if matrix.gated(name)])

    @on_linux
    def test_the_staged_epoch_keeps_the_same_contract(self):
        """Run what differs by epoch again in a process of the staged one, up to the grader."""
        if registry.STAGED in (None, EPOCH):
            self.skipTest("no other epoch is staged")
        names = [f"runner.test_voice.VoiceRunner.{name}" for name in (
            "test_the_harness_plays_speech_to_every_agent_that_can_queue_it", "test_agents_log_only_what_their_stack_observes",
            "test_every_clean_limit_is_gated", "test_every_clean_cell_runs_before_an_impaired_one", "test_clean_and_publication",
            "test_agents_that_queue_speech_say_when_they_got_it", "test_every_row_shares_the_speaker",
            "test_a_delay_never_hides_a_bad_clock", "test_the_grader_hears_the_shared_speaker")]
        done = subprocess.run([sys.executable, "-m", "unittest", *names], cwd=matrix.ROOT, text=True, capture_output=True,
                              env=os.environ | {registry.VARIABLE: str(registry.STAGED)})
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn(f"Ran {len(names)} tests", done.stderr)

    def test_every_row_shares_the_speaker(self):
        native = {"ws-opus", "ws-pcm16", "moq-native-direct", "moq-native-relay", "webrtc-pion-p2p"}
        self.assertEqual({name for name, row in matrix.VOICE_ROWS.items() if row.presentation == "runner"}, native)
        for name in matrix.VOICE_ROWS:
            with self.subTest(name=name):
                if name in native:
                    evidence, heard = self.present(name)
                    self.assertEqual(heard, [-10, 37])
                    self.assertEqual((evidence["source"], evidence["applied"]), ("runner", dict(audio_output_ms=30)))
                    # A row that already delayed its reply would be delayed twice.
                    for observed in (SPEAKER, ROOM):
                        with self.assertRaisesRegex(ValueError, "hand-off"):
                            self.present(name, observed, kind="aec")
                else:
                    evidence, heard = self.present(name, SPEAKER)
                    self.assertEqual(heard, [-40, 7])
                    self.assertEqual((evidence["source"], evidence["observed"]), ("browser", SPEAKER))
                    self.assertNotIn("applied", evidence)
                    with self.assertRaisesRegex(ValueError, "missing the browser's"):
                        self.present(name)
                self.assertEqual(evidence["plane"], "user")
                # No row's agent has a speaker.
                with self.assertRaisesRegex(ValueError, "no output device"):
                    self.present(name, None if name in native else SPEAKER, agent=SPEAKER)

    def test_browser_on_another_device(self):
        # 32 is how Chromium rounds the same speaker for a page without a microphone.
        for bad in (0, 10, 28.9, 32, 60, None, "30"):
            for kind in ("clean", "aec"):
                with self.subTest(bad=bad, kind=kind), self.assertRaisesRegex(ValueError, "30 ms of audio output"):
                    self.present("webrtc-chrome-default", dict(audio_output_ms=bad), kind=kind)
        # Only the echo scenario plays through the room.
        evidence, heard = self.present("webrtc-chrome-default", ROOM, kind="aec")
        self.assertEqual((evidence, heard), (dict(plane="room", source="room", observed=ROOM), [-40, 7]))
        with self.assertRaisesRegex(ValueError, "30 ms of audio output"):
            self.present("webrtc-chrome-default", ROOM)

    def test_the_reply_counts_from_its_first_hand_off(self):
        self.present("ws-opus", handoff=5000.5, burst=5000)
        # A live track's own origin is a 10 ms block before its first hand-off.
        for bad in (dict(handoff=5010), dict(handoff=4990), dict(burst=4990)):
            with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, "first hand-off"):
                self.present("webrtc-chrome-default", SPEAKER, **bad)

    def test_a_delay_never_hides_a_bad_clock(self):
        # From Epoch 4 the harness makes the agent's playout clock, and receipts 1 ms apart are only a burst.
        for bad in (dict(down=(7, 8)), dict(down=(40, 7)), *([dict(up=(7, 8))] if EPOCH < 4 else [])):
            with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, "voice audio"):
                self.present("ws-opus", **bad)
        # performance.now() restarts per page, and Date.now() is wall time.
        for origin in (12.5, 3995.0, 5980.0, 1.8e12):
            with self.subTest(origin=origin), self.assertRaisesRegex(ValueError, "monotonic clock"):
                self.present("ws-opus", origin=origin, down=(0, 25))
        # The receipts have a clock of their own to get wrong.
        with self.assertRaisesRegex(ValueError, "monotonic clock"):
            self.present("ws-opus", lead=4990)

    @on_linux
    @patch.object(run, "voice_inputs", fixture_inputs(stamp_reply))
    @patch.object(matrix.VoiceRow, "executable", FIXTURE)
    @patch.object(run, "VOICE_SEEDS", (1,))
    def test_the_grader_hears_the_shared_speaker(self):
        heard = []

        def record(source, work, destination):
            reply = json.loads((work / "downlink_timestamps.json").read_text())
            heard.append(reply["audio"][0]["capture_ms"] - reply["origin_ms"])
            fixture_grade(source, work, destination)

        with graded_by(record):
            for name, delay in (("ws-opus", 37), ("moq-native-direct", 37), ("moq-js-direct", 7)):
                with self.subTest(name=name):
                    output = self.root / name
                    run.run_voice(output, adapter=name, profile="clean")
                    self.assertAlmostEqual(heard[-1], delay, 5)
                    evidence = json.loads((output / VoiceCell(name, "clean").path / "1/presentation.json").read_text())
                    self.assertEqual(evidence["downlink"]["source"], "runner" if delay == 37 else "browser")

            for name, observed in (("ws-opus", SPEAKER), ("moq-js-direct", {"audio_output_ms": 10}), ("moq-js-direct", ROOM)):
                with (self.subTest(name=name, observed=observed),
                      patch.object(matrix.VoiceRow, "executable", self.fixture(presentation=observed)),
                      self.assertRaisesRegex(ValueError, "hand-off|30 ms of audio output")):
                    run.run_voice(self.root / "void", adapter=name, profile="clean")

    def test_only_browser_rows_run_aec(self):
        rows = {"webrtc-chrome-default", "webrtc-chrome-tuned", "webrtc-livekit-sfu", "moq-js-direct", "moq-js-relay"}
        cells = set(voice_matrix())
        self.assertEqual({cell.adapter for cell in cells if cell.profile == "aec"}, rows)
        # Every other pair of row and profile stays, but for the budgets that a row has none of.
        others = [name for name in matrix.voice_profiles() if name != "aec"]
        swept = sum("max_latency_ms" in scenario_policy(name) for name in others)
        self.assertEqual(len(cells), len(matrix.VOICE_ROWS) * len(others) - sum(not row.budgeted for row in matrix.VOICE_ROWS.values()) * swept + len(rows))
        for name in matrix.VOICE_ROWS.keys() - rows:
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, "no Voice cell"):
                run.run_voice(self.root / name, adapter=name, profile="aec")
        # A listed row that skips it leaves the matrix incomplete.
        completed = {(cell, seed): {} for cell in cells for seed in VOICE_SEEDS}
        for seed in VOICE_SEEDS:
            del completed[VoiceCell("moq-js-direct", "aec"), seed]
        with self.assertRaisesRegex(ValueError, "incomplete"):
            index(self.root, completed)

    def test_synthesis_follows_the_shared_schedule(self):
        def verify(handoffs, transport="quic", first=1000.0, reply_ms=8090):
            (self.root / "agent").mkdir(exist_ok=True)
            (self.root / "agent/agent.json").write_text(json.dumps({"tts_handoff_ms": handoffs}))
            (self.root / "agent/agent.events.jsonl").write_text(json.dumps({"event": "first_audio", "monotonic_ms": first}) + "\n")
            verify_synthesis(self.root / "agent", transport=transport, reply_ms=reply_ms, speed=matrix.TTS_SPEED)

        def paced(speed, late=0.0):
            return [1000 + i * 20 / speed + (late if i else 0) for i in range(405)]

        verify(paced(6))
        verify(paced(6, late=99))
        # A busy host's stall that the synthesizer catches up on.
        verify([max(at, 1250) if i >= 40 else at for i, at in enumerate(paced(6))])
        # A WebRTC track plays the same schedule out in real time.
        verify(paced(6), "webrtc-udp")
        verify(paced(1, late=99), "webrtc-udp")
        for handoffs, transport, reason in (
                ([at + (110 if 40 <= i < 60 else 0) for i, at in enumerate(paced(6))], "quic", "backwards"),
                (paced(1000), "quic", "outran"), (paced(1000), "webrtc-udp", "outran"), (paced(7), "quic", "outran"),
                (paced(5), "quic", "fell behind"), (paced(1), "websocket", "fell behind"), (paced(6, late=101), "quic", "fell behind"),
                (paced(0.9), "webrtc-udp", "fell behind"), (paced(6)[:-1], "quic", "whole reply"),
                # Blocked on a full send buffer through the second half.
                ([at + (501 if i > 300 else 0) for i, at in enumerate(paced(6))], "websocket", "fell behind"),
                (None, "quic", "did not observe"), ([*paced(6)[:-1], None], "quic", "did not observe")):
            with self.subTest(reason=reason, transport=transport), self.assertRaisesRegex(ValueError, reason):
                verify(handoffs, transport)
        # The caller hearing the reply is not the agent starting it.
        with self.assertRaisesRegex(ValueError, "first_audio"):
            verify(paced(6), first=1150.0)

    def test_blackout_must_hit_the_reply(self):
        def share(during, after, drops=10, queued=(0, 0), encoded=33_000):
            """Each side is its bytes and packets, after a link that carried 30 KB in 200 packets."""
            def at(*sides):
                return {"bytes": 30_000 + sum(side[0] for side in sides), "packets": 200 + sum(side[1] for side in sides)}

            return unsent_share({
                "loss_start_offered": at(), "loss_end_offered": at(during), "drops": drops,
                "loss_end_delivered": at((-queued[0], -queued[1])), "end_delivered": at(after)}, encoded)

        # Captured on ws-opus, moq-native-direct and ws-pcm16 at a third of the reply.
        self.assertGreater(share((8052, 32), (26420, 40), encoded=30_936), 0.5)
        self.assertGreater(share((26815, 173), (27249, 60)), 0.5)
        self.assertGreater(share((57532, 38), (306195, 210), encoded=388_800), 0.5)
        # Lost for good and never sent again.
        self.assertGreater(share((34616, 194), (300, 4)), 0.5)
        for bad in (
                # Captured before the shared schedule, when the reply had already crossed.
                dict(during=(1089, 9), after=(558, 5)), dict(during=(0, 0), after=(314, 3), drops=0),
                dict(during=(26815, 173), after=(27249, 60), drops=0),
                # The last 30% in a packet per frame, sent twice.
                dict(during=(18_000, 120), after=(18_000, 120)),
                # What was still queued as the loss began had escaped it.
                dict(during=(2000, 9), after=(3000, 9), queued=(30_000, 20))):
            with self.subTest(bad), self.assertRaisesRegex(ValueError, "idle link|unsent when"):
                share(**bad)
        for missing in (None, {}, {"drops": 3}):
            with self.assertRaisesRegex(ValueError, "missing kernel counters"):
                unsent_share(missing, 33_000)

    def test_anchor_consumes_complete_lines_once(self):
        started = time.monotonic() * 1000
        offsets = {}
        def poll():
            return network._anchor_time(self.root, "first-audio", started, offsets)

        self.assertIsNone(poll())
        stamp = time.monotonic() * 1000
        event = json.dumps(dict(event="first_audio", monotonic_ms=stamp)) + "\n"
        (self.root / "caller").mkdir()
        (self.root / "agent").mkdir()
        (self.root / "caller/caller.events.jsonl").write_text(event)
        path = self.root / "agent/agent.events.jsonl"
        path.write_text('{"event":"listening"}\n' + event[:-2])
        self.assertIsNone(poll())
        with path.open("a") as stream:
            stream.write(event[-2:])
        self.assertEqual(poll(), stamp)
        self.assertIsNone(poll())

    def test_anchor_must_share_the_capture_clock(self):
        started = time.monotonic() * 1000
        (self.root / "caller").mkdir()
        path = self.root / "caller/caller.events.jsonl"

        def anchor(stamp):
            path.write_text(json.dumps({"event": "utterance_started", "monotonic_ms": stamp}) + "\n")
            return network._anchor_time(self.root, "utterance", started, {})

        now = time.monotonic() * 1000
        self.assertEqual(anchor(now), now)
        # performance.now() restarts per page, and Date.now() is wall time.
        for bad in (12.5, time.time() * 1000, None):
            with self.assertRaisesRegex(ValueError, "monotonic clock"):
                anchor(bad)

    def test_the_command_starts_in_the_epoch_it_names(self):
        def ask(*options):
            return subprocess.run([sys.executable, "-m", "runner.voice", *options, "--help"], cwd=matrix.ROOT, text=True, capture_output=True,
                                  # Wide enough that argparse wraps no path.
                                  env=os.environ | dict(COLUMNS="1000"))

        for options in ((), ("--epoch", str(EPOCH))):
            shown = ask(*options)
            self.assertEqual(shown.returncode, 0, shown.stderr)
            self.assertIn(f"(default: runs/voice-epoch-{EPOCH}/new-run)", " ".join(shown.stdout.split()))
        invalid = next(number for number in range(1, EPOCH + 2) if number not in registry.SELECTABLE)
        self.assertIn("invalid choice", ask("--epoch", str(invalid)).stderr)

    def test_publication_requires_unchanged_complete_evidence(self):
        cells = [VoiceCell("ws-opus", "clean"), VoiceCell("ws-pcm16", "clean")]
        completed = receipts(self.root, cells, VOICE_SEEDS, bundle.REQUIRED, json.dumps(good_report()), bundle.fingerprint)
        cell, seed = cells[-1], VOICE_SEEDS[-1]
        path = self.root / cell.path / str(seed)
        with patch.object(bundle, "voice_matrix", return_value=cells):
            published = index(self.root, completed)
            self.assertEqual(published["cells"]["ws-opus/clean/sender"]["downlink.visqol_mos"]["median"], 4.6)
            partial = dict(completed)
            partial.popitem()
            with self.assertRaisesRegex(ValueError, "incomplete"):
                index(self.root, partial)
            with patch.dict(bundle.POLICY, epoch=EPOCH + 1), self.assertRaisesRegex(ValueError, "different epochs"):
                index(self.root, completed)
            # A report from another epoch voids the bundle even with a matching receipt.
            report = path / "report.json"
            report.write_text(json.dumps({**good_report(), "epoch": EPOCH - 1}))
            with self.assertRaisesRegex(ValueError, "changed evidence"):
                index(self.root, completed)
            expected = "missing or invalid voice provenance text_normalizer_version" if EPOCH >= 4 else "unsupported voice report schema"
            with self.assertRaisesRegex(ValueError, expected):
                index(self.root, {**completed, (cell, seed): bundle.fingerprint(path)})

    def test_index_carries_contention_rerun_provenance(self):
        cells = [VoiceCell("ws-opus", "clean")]
        completed = receipts(self.root, cells, VOICE_SEEDS, bundle.REQUIRED, json.dumps(good_report()), bundle.fingerprint)
        rerun = dict(cell=str(cells[0].path), seed=1, attempt=1, reason="contended host", timestamp_utc="2026-12-27T18:00:00Z")
        with patch.object(bundle, "voice_matrix", return_value=cells):
            self.assertEqual(index(self.root, completed, [rerun])["contention_reruns"], [rerun])

    def test_only_live_capture_keeps_a_second_of_step_margin(self):
        from adapters.voice_live import Live
        long_tts = "tts-blackout-1500-mid" if registry.SELECTED.number >= 4 else "tts-blackout-2000"

        def check(output, *, adapter):
            (output / VoiceCell(adapter, long_tts).path / "1").mkdir(parents=True)
            self.verify_rebind(scheduled_ms=0, timestamp_ms=999)
            with self.assertRaisesRegex(ValueError, "delta_ms=1000 limit_ms=1000"):
                self.verify_rebind(scheduled_ms=0, timestamp_ms=1000)

        with (patch.object(netns, "STEP_LATE_MS", 100), patch("runner.test_build.build"),
              patch("adapters.voice_live.live_slot", return_value=nullcontext()) as slot,
              patch.object(run, "run_voice", side_effect=check) as capture):
            Live.capture(self.root, [VoiceCell("ws-opus", long_tts)])
            slot.assert_called_once_with(pool=Live.SLOT_POOL)
            capture.assert_called_once()
            with self.assertRaisesRegex(ValueError, "delta_ms=100 limit_ms=100"):
                self.verify_rebind(scheduled_ms=0, timestamp_ms=100)

    def verify_rebind(self, *, scheduled_ms=0.5, timestamp_ms=1.0, **update):
        path = self.root / "impairment.report.json"
        report = {"backend": "linux-netem", "profile": "nat-rebind", "seed": 2,
                  "pids": {"caller": 2, "agent": 3},
                  "veth": {"up_bytes": 250, "down_bytes": 250}, "rebinds": 1, "rebind_verified": True, "verify": True, "exit_code": 0,
                  "anchor_ms": 0, "rebind_ms": 0.5, "rebind_detected_ms": None,
                  "phase_evidence": [dict(phase=0, rebind=True, counter=250, scheduled_ms=scheduled_ms,
                                           requested_ms=0.5, rebound_ms=0.5, timestamp_ms=timestamp_ms)],
                  "raw": {way: {"tx_bytes": 250, "qdisc": {"kind": "netem", "bytes": 250, "options": {"seed": 2}}}
                          for way in ("up", "down")}}
        path.write_text(json.dumps({**report, **update}))
        return verify_impairment(path, direction="up", encoded_bytes=500, profile="nat-rebind",
                                 seed=2, require_rebind=True)

    def test_byte_floor_rebind_and_backend(self):
        self.assertTrue(self.verify_rebind().byte_floor)
        for pids in (None, dict(caller=2, agent=0), dict(caller=2, agent=2), dict(impaired=2, peer=3)):
            with self.subTest(pids=pids), self.assertRaisesRegex(ValueError, "field=pids"):
                self.verify_rebind(pids=pids)
        for bad in ((dict(rebinds=0),) if registry.SELECTED.number < 4 else ()) + (dict(exit_code=-15),):
            with self.assertRaises(ValueError):
                self.verify_rebind(**bad)
        # Early, never scheduled, and as late as the limit.
        for scheduled in (1.5, None, -999):
            with self.subTest(scheduled=scheduled), self.assertRaisesRegex(ValueError, "off schedule"):
                self.verify_rebind(scheduled_ms=scheduled)

    def test_netem_seed_readback(self):
        for way in ("up", "down"):
            for options in ({}, {"seed": 1}, {"seed": True}, {"seed": 2.0}):
                raw = self.verify_rebind().raw["raw"]
                raw[way]["qdisc"]["options"] = options
                with self.subTest(way=way, options=options), self.assertRaisesRegex(ValueError, f"{way}.qdisc.options.seed"):
                    self.verify_rebind(raw=raw)

    def test_traffic_in_both_directions(self):
        # The primary direction must carry half the encoded bytes. One byte suffices on the reverse path.
        for way, short in (("up", 249), ("down", 0)):
            for field in ("veth", "tx_bytes", "qdisc"):
                report = self.verify_rebind().raw
                reading = report["raw"][way]
                if field == "veth":
                    report["veth"][f"{way}_bytes"] = short
                    update = {"veth": report["veth"]}
                elif field == "tx_bytes":
                    reading["tx_bytes"] = short
                    update = {"raw": report["raw"]}
                else:
                    reading["qdisc"]["bytes"] = short
                    update = {"raw": report["raw"]}
                with self.subTest(way=way, field=field), self.assertRaisesRegex(ValueError, f"field=.*{way}"):
                    self.verify_rebind(**update)

    @on_linux
    @patch.object(run, "voice_inputs", fixture_inputs(stamp_reply))
    @patch.object(matrix.VoiceRow, "executable", FIXTURE)
    @graded_by(fixture_grade)
    @patch.object(run, "VOICE_SEEDS", (1,))
    def test_stalled_caller_audio_is_void(self):
        run.run_voice(self.root / "good", adapter="moq-js-direct", profile="clean")
        path = self.root / "good" / VoiceCell("moq-js-direct", "clean").path / "1/adapter.json"
        data = json.loads(path.read_text())
        row = matrix.VOICE_ROWS["moq-js-direct"]
        for playout, reason in (({"speaker_withdrawn_ms": 0}, None), ({"speaker_withdrawn_ms": 51}, "fell 51 ms behind"),
                                ({}, "speaker clock"), ({"speaker_withdrawn_ms": -1}, "speaker clock")):
            path.write_text(json.dumps({**data, "playout": playout}))
            with self.subTest(playout), self.assertRaisesRegex(ValueError, reason) if reason else nullcontext():
                verify_adapter(path, row, mode="sender", max_latency_ms=data["max_latency_ms"], diagnostic=True)

    def test_only_epoch_4_grades_a_call_that_never_recovers(self):
        silent, spoken = {"agent": {"tts_handoff_ms": []}}, {"agent": {"tts_handoff_ms": [1]}}
        for rebinds in (0, 1):
            backend = dict(profile="nat-rebind", rebinds=rebinds)
            self.assertFalse(unrecovered(backend, silent, 3))
            self.assertTrue(unrecovered(backend, silent, 4))
        self.assertFalse(unrecovered(dict(profile="nat-rebind", rebinds=1), spoken, 4))
        with self.assertRaisesRegex(ValueError, "never saw"):
            unrecovered(dict(profile="nat-rebind", rebinds=0), spoken, 4)
        # Silence is only a result where the epoch grades one.
        for profile in ("clean", "aec"):
            self.assertFalse(unrecovered(dict(profile=profile, rebinds=0), silent, 4))
        for value in (None, {}, {"agent": {}}, {"agent": {"tts_handoff_ms": None}}):
            self.assertFalse(unrecovered(dict(profile="nat-rebind", rebinds=1), value or {}, 4))

    def write_roles(self, **agent):
        """Write what a good call's two roles report, with these changes to the agent's."""
        caller = {
            "mode": "sender", "adapter": "ws-opus", "transport": "websocket",
            "negotiated_codec": "opus", "sample_rate_hz": 48000, "channels": 1,
            "max_latency_ms": 750, "bitrate_bps": 32000,
            "encoder_backend": "fixture-encoder", "decoder_backend": "fixture-decoder",
            "topology": "direct", "codec": "opus",
            "versions": dict.fromkeys(("go", "coder-websocket", "libopus"), "1.0.0"), "encoded_bytes": {"up": 100},
        }
        agent = {
            **caller, "mode": "agent", "local": "10.231.0.2:1234",
            "encoded_bytes": {"down": 100}, **agent,
        }
        for role, data in (("caller", caller), ("agent", agent)):
            (self.root / role).mkdir(exist_ok=True)
            (self.root / role / f"{role}.json").write_text(json.dumps(data))
            (self.root / role / f"{role}.metadata.json").write_text("{}")

    def test_missing_role_observations_have_context(self):
        for role, key, field in (("agent", "local", "local"), ("caller", "max_latency_ms", "max_latency_ms"),
                                 ("agent", "max_latency_ms", "max_latency_ms"),
                                 ("agent", "topology", "topology"), ("caller", "codec", "codec"),
                                 ("caller", "encoded_bytes", "encoded_bytes.up"),
                                 ("agent", "encoded_bytes", "encoded_bytes.down")):
            with self.subTest(role=role, key=key):
                self.write_roles()
                path = self.root / role / f"{role}.json"
                data = json.loads(path.read_text())
                del data[key]
                path.write_text(json.dumps(data))
                with self.assertRaisesRegex(ValueError, f"field={role}.{field} expected=.* actual="):
                    merge_roles(self.root, {"target": "10.231.0.2:1234"})

    def test_symlinked_role_manifest_and_metadata_are_rejected(self):
        self.write_roles()
        for relative, label in (("caller/caller.json", "caller manifest"),
                                ("agent/agent.metadata.json", "agent metadata")):
            path = self.root / relative
            saved = path.with_suffix(path.suffix + ".saved")
            path.rename(saved)
            path.symlink_to(saved)
            with self.subTest(relative=relative), self.assertRaisesRegex(ValueError, f"symlinked {label}"):
                merge_roles(self.root, {"target": "10.231.0.2:1234"})
            path.unlink()
            saved.rename(path)

    def test_live_roles_must_agree_and_have_no_synthetic_marker(self):
        for role in ("caller", "agent"):
            for key, bad in (("topology", "relay"), ("codec", "pcm16"), ("synthetic", False)):
                self.write_roles()
                path = self.root / role / f"{role}.json"
                path.write_text(json.dumps(json.loads(path.read_text()) | {key: bad}))
                with self.subTest(role=role, key=key), self.assertRaisesRegex(ValueError, key):
                    merge_roles(self.root, {"target": "10.231.0.2:1234"})

    def test_agent_renegotiation_is_rejected(self):
        self.write_roles(renegotiated=True)
        with self.assertRaisesRegex(ValueError, "renegotiation"):
            merge_roles(self.root, {"target": "10.231.0.2:1234"})

    def test_only_runner_stamps_policy(self):
        self.write_roles()
        for role in ("caller", "agent"):
            path = self.root / role / f"{role}.metadata.json"
            for key in ("scenario", "scenario_kind", "rebind_ms", "ip_rebind_ms", "rebind_window_ms",
                        "uplink_asset_id", "downlink_asset_id", "echo_gain", *matrix.AEC_KEYS):
                path.write_text(json.dumps({key: 0}))
                with self.subTest(role=role, key=key), self.assertRaisesRegex(ValueError, f"field={role}.metadata.*{key}"):
                    merge_roles(self.root, {"target": "10.231.0.2:1234"})
            path.write_text("{}")
        (self.root / "agent/agent.metadata.json").write_text('{"burst_origin_ms": 123}')
        (self.root / "caller/caller.metadata.json").write_text('{"render_tap": true}')
        self.assertEqual(merge_roles(self.root, {"target": "10.231.0.2:1234"}), dict(burst_origin_ms=123, render_tap=True))

    def test_a_starved_call_names_the_host(self):
        for number, wait_ms in enumerate((host.MAX_WAIT_MS, host.MAX_WAIT_MS + 1)):
            call = self.root / str(number)
            call.mkdir()
            (call / "host.jsonl").write_text("".join(json.dumps(dict(ignored_wait_ms=ms)) + "\n" for ms in (wait_ms, 0)))
        quiet, starved = self.root / "0", self.root / "1"
        # A pass is a pass, however starved.
        with blame_host([starved]):
            pass
        with self.assertRaisesRegex(AssertionError, "^lost speech$"), blame_host([quiet]):
            raise AssertionError("lost speech")
        with self.assertRaisesRegex(AssertionError, "contended host.* 21 ms") as raised, blame_host([quiet, starved]):
            raise AssertionError("lost speech")
        self.assertEqual(str(raised.exception.__cause__), "lost speech")
        # An adapter's own error keeps its type.
        with self.assertRaisesRegex(ValueError, "no FEC") as raised, blame_host():
            with patch.object(host, "sample", return_value=dict(time_ns=0, max_wait=dict(wait_ms=90))):
                idle_sample(None)
            raise ValueError("no FEC")
        self.assertIn("contended host", raised.exception.__notes__[0])
        with self.assertRaises(ValueError) as raised, blame_host():
            raise ValueError("no FEC")
        self.assertFalse(hasattr(raised.exception, "__notes__"))

    def test_contended_capture_is_void(self):
        idle = dict(time_ns=0, idle_s=0, cpu_s=0, steal_s=0, used_bytes=0, max_wait=dict(wait_ms=0))
        for reason, samples in (("saturation", [{**idle, "time_ns": i * 10**9, "cpu_s": i} for i in range(3)]),
                                ("waited", [{**idle, "max_wait": dict(wait_ms=host.MAX_WAIT_MS + 1)}])):
            process = MagicMock(returncode=None, pid=os.getpid())
            with (self.subTest(reason=reason), tempfile.TemporaryDirectory(dir=self.root) as work,
                  patch.object(matrix.VoiceRow, "executable", FIXTURE),
                  patch.object(supervisor.subprocess, "Popen") as spawn,
                  patch.object(run, "sample", side_effect=samples),
                  patch.object(supervisor.os, "killpg") as cleanup):
                source = Path(work, "source")
                stamp_reply(None, source)
                spawn.return_value.__enter__.return_value = process
                with self.assertRaisesRegex(host.ContendedHost, reason):
                    run.capture(matrix.VOICE_ROWS["ws-opus"], 750, source, Path(work),
                                policy=scenario_policy("clean"), profile=VoiceCell("ws-opus", "clean").profile_text(1))
                cleanup.assert_called_once()

    @on_linux
    @patch.object(run, "voice_inputs", fixture_inputs(stamp_reply))
    def test_failed_bind_cleans_stage(self):
        with patch.object(matrix.VoiceRow, "executable", Path(sys.executable)):
            with self.assertRaises(subprocess.CalledProcessError):
                run.run_voice(self.root / "output", adapter="ws-opus", profile="clean")
        self.assertEqual(list(self.root.iterdir()), [])


@unittest.skipUnless(graded_outages("nat-rebind"), "only Epoch 4 and later grade a call that never recovers")
class StagedRebind(Isolated):
    adapter, verify, verify_rebind, write_roles = (
        VoiceRunner.adapter, VoiceRunner.verify, VoiceRunner.verify_rebind, VoiceRunner.write_roles)
    PHASE = dict(phase=0, counter=250, scheduled_ms=0.5, requested_ms=5999, timestamp_ms=1.0, rebind=True, rebound_ms=6000)
    MOVED = dict(phase_evidence=[PHASE], anchor_ms=1000, rebind_ms=5000, rebind_verified=True)

    def test_the_kernel_proves_every_address_change(self):
        for rebinds in (0, 1):
            for detected in (None, 4999, 5001.5):
                with self.subTest(rebinds=rebinds, detected=detected):
                    verdict = self.verify_rebind(**self.MOVED, rebinds=rebinds, rebind_detected_ms=detected)
                    self.assertEqual((verdict.rebinds, verdict.raw["rebind_detected_ms"]), (rebinds, detected))
        good = dict(self.MOVED, rebind_detected_ms=None)
        for field, change in (("rebind_verified", dict(rebind_verified=False)), ("rebind_verified", dict(rebind_verified=1)),
                              ("rebind_ms", dict(rebind_ms=4000)), ("rebind_ms", dict(rebind_ms=None)), ("rebind_ms", dict(anchor_ms=None)),
                              ("rebind_ms", dict(phase_evidence=[dict(self.PHASE, rebind=False)])),
                              ("rebind_detected_ms", dict(rebind_detected_ms=4998)), ("rebind_detected_ms", dict(rebind_detected_ms=float("nan"))),
                              ("rebind_detected_ms", dict(rebind_detected_ms=True)), ("rebinds", dict(rebinds=-1)), ("rebinds", dict(rebinds=None))):
            for rebinds in (0, 1):
                with self.subTest(change=change, rebinds=rebinds), self.assertRaisesRegex(ValueError, f"field={field}"):
                    self.verify_rebind(**{**good, "rebinds": rebinds, **change})
        # An explicit null is valid above, but the field itself is required.
        with self.assertRaisesRegex(ValueError, "field=rebind_detected_ms"):
            verify_kernel_rebind(self.MOVED)
        with self.assertRaisesRegex(ValueError, "field=rebind_verified"):
            verify_kernel_rebind(dict(phase_evidence=[]))

    def test_the_published_detection_is_the_callers_own(self):
        backend = dict(profile="nat-rebind", anchor_ms=1000, rebind_detected_ms=5250.5)
        verify_detection(backend, dict(rebind_detected_monotonic_ms=6250.5))
        verify_detection(dict(backend, rebind_detected_ms=None), dict(rebind_detected_monotonic_ms=None))
        verify_detection(dict(profile="clean"), {})
        # Losing or inventing one is what a careless report of a dead call would do.
        for detected, manifest in ((5250.5, {}), (None, {}), (None, dict(rebind_detected_monotonic_ms=6250.5)),
                                   (5250.5, dict(rebind_detected_monotonic_ms=None)), (5250.5, dict(rebind_detected_monotonic_ms=6251))):
            with self.subTest(detected=detected, manifest=manifest), self.assertRaisesRegex(ValueError, "rebind_detected"):
                verify_detection(dict(backend, rebind_detected_ms=detected), manifest)

    def test_only_what_the_reply_would_show_may_be_missing(self):
        for name in matrix.VOICE_ROWS:
            data = self.adapter(name)
            data["agent"]["tts_handoff_ms"] = []
            data["encoded_bytes"]["down"] = 0
            data["decoder_backend"] = data["agent"]["encoder_backend"] = None
            with self.subTest(name=name):
                self.verify(data, nonrecovery=True)
                # Late bytes that a socket still held do not bring the reply back.
                self.verify({**data, "encoded_bytes": dict(up=100, down=7), "decoder_backend": "fixture"}, nonrecovery=True)
                with self.assertRaisesRegex(ValueError, "backend|encoded_bytes"):
                    self.verify(data)
                for role, key in ((data, "encoder_backend"), (data["agent"], "decoder_backend")):
                    kept, role[key] = role[key], None
                    with self.assertRaisesRegex(ValueError, key):
                        self.verify(data, nonrecovery=True)
                    role[key] = kept
                missing = {key: value for key, value in data.items() if key != "decoder_backend"}
                with self.assertRaisesRegex(ValueError, "decoder_backend"):
                    self.verify(missing, nonrecovery=True)
                with self.assertRaisesRegex(ValueError, "encoded_bytes"):
                    self.verify({**data, "encoded_bytes": dict(up=0, down=0)}, nonrecovery=True)

    def test_queued_speech_after_hangup_is_not_live_cpu_time(self):
        # Three chunks arrive together 1 ms before the live observation ends.
        for role in ("agent", "caller"):
            (self.root / role).mkdir()
        write_wav(self.root / "agent/audio.wav", np.zeros(3 * 960, "i2"))
        write_wav(self.root / "caller/downlink.wav", np.zeros(0, "i2"))
        receipts = [dict(sample=i * 960, received_ms=1999) for i in range(3)]
        (self.root / "agent/timestamps.json").write_text(json.dumps(dict(origin_ms=1000, received=receipts)))
        (self.root / "caller/downlink_timestamps.json").write_text(json.dumps(dict(origin_ms=1000, audio=[])))
        (self.root / "metadata.json").write_text("{}")
        (self.root / "wire_bytes_series.jsonl").write_text("".join(json.dumps(dict(timestamp_ms=t)) + "\n" for t in (900, 2000)))
        manifest = dict(agent=dict(min_latency_ms=None, tts_handoff_ms=[]), presentation=SPEAKER)
        present(matrix.VOICE_ROWS["moq-js-direct"], "nat-rebind", manifest, self.root, nonrecovery=True)
        self.assertEqual(json.loads((self.root / "presentation.json").read_text())["active_ms"], [1000, 1999])
        self.assertEqual(json.loads((self.root / "timestamps.json").read_text())["received"], receipts)

    def test_a_missing_reply_is_silent_on_both_ends(self):
        self.write_roles(encoded_bytes={"down": 0}, encoder_backend=None)
        with self.assertRaisesRegex(ValueError, "encoded_bytes.down"):
            merge_roles(self.root, {"target": "10.231.0.2:1234"})
        merge_roles(self.root, {"target": "10.231.0.2:1234"}, nonrecovery=True)
        write_wav(self.root / "caller/downlink.wav", np.zeros(0, "i2"))
        # An agent that never spoke may not have logged anything.
        verify_silence(self.root)
        log = self.root / "agent/agent.events.jsonl"
        log.symlink_to("missing")
        with self.assertRaisesRegex(ValueError, "symlinked agent events"):
            verify_silence(self.root)
        log.unlink()
        reply = self.root / "caller/downlink.wav"
        reply.rename(self.root / "empty.wav")
        reply.symlink_to(self.root / "empty.wav")
        with self.assertRaisesRegex(ValueError, "symlinked downlink.wav"):
            verify_silence(self.root)
        reply.unlink()
        (self.root / "empty.wav").rename(reply)
        (self.root / "agent/agent.events.jsonl").write_text('{"event":"utterance_started","monotonic_ms":1}\n')
        verify_silence(self.root)
        (self.root / "agent/agent.events.jsonl").write_text('{"event":"first_audio","monotonic_ms":1}\n')
        with self.assertRaisesRegex(ValueError, "first_audio"):
            verify_silence(self.root)
        (self.root / "agent/agent.events.jsonl").unlink()
        write_wav(self.root / "caller/downlink.wav", np.zeros(960, "i2"))
        with self.assertRaisesRegex(ValueError, "downlink.wav"):
            verify_silence(self.root)
