"""Drive a Voice adapter through the real two-netns runner on synthetic speech.

Nothing here is scored: the tests check transport, evidence and impairment
without the corpus download or the speech recognizer. The runner's Clean gate
judges speech quality, which a busy host would fail here.
"""

import json
import shutil
import sys
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from pathlib import Path
from unittest.mock import patch

import numpy as np

from adapters.live_slots import live_slot, pool_size
from grader import audio
from grader.audio import RATE, VOICE_PILOT, read_wav, write_wav, pilot
from grader import perceptual
from grader.stamp import VOICE_MANIFEST, VOICE_ROLES
from grader.voice import score
from grader.voice.recovery import graded_outages, unrecovered
from grader.voice.clock import _alignment, _clock, agent_clock, playout_floor
from runner import netns
from runner.build_test_helpers import built
from runner.test_voice import Isolated, blame_host, fixture_inputs, grade_evidence, graded_by, idle_sample
from runner.voice import bundle, run
from runner.voice.matrix import AEC, POLICY, VoiceCell, latency_budget, min_latency_budget, scenario_policy

# The utterance must outlast the 5 s address rotation.
UTTERANCE_S = 6.5
ROOM = VOICE_ROLES[AEC["rir_asset_id"]][1]


def pilot_config():
    """Build the complete stamped pilot configuration for the selected epoch."""
    chip_samples = POLICY.get("pilot_chip_samples", VOICE_PILOT["pilot_chip_samples"])
    pilot_seed = POLICY.get("pilot_seed", VOICE_PILOT["pilot_seed"])
    return {**VOICE_PILOT, "pilot_seed": pilot_seed, "pilot_chip_samples": chip_samples, "pilot_chip_rate_hz": RATE / chip_samples}


def utterance_s(profile):
    policy = scenario_policy(profile)
    if policy["kind"] in ("clean", "cold-connect", "downlink-blackout"):
        return 2.5
    if policy.get("placement") == "mid":
        # The mid-turn loss ends at 3 s. Keep a full second of recovery.
        return 4
    return UTTERANCE_S


def synthetic_corpus(cache, source, profile, reply_s, speak_s=None):
    """Write syllable-like noise bursts under the pinned asset IDs."""
    source.mkdir()
    noise = np.random.default_rng(3)
    config = pilot_config()
    for asset_id, seconds in ((POLICY["uplink_asset_id"], speak_s or utterance_s(profile)), (POLICY["downlink_asset_id"], reply_s)):
        count = int(seconds * RATE)
        syllables = np.abs(np.sin(np.arange(count) * np.pi * 3 / RATE))
        speech = np.convolve(noise.normal(0, 9000, count), np.hanning(24) / 12, "same") * syllables
        path = VOICE_ROLES[asset_id][1]
        write_wav(source / path, np.clip(speech + pilot(count, config), -32768, 32767))
    assets = [dict(id=POLICY[key], role=role, path=VOICE_ROLES[POLICY[key]][1], transcript="hello",
                   word_timestamps_ms=[500 * seconds] if role == "caller_prompt" else None, **config)
              for (key, role), seconds in zip((("uplink_asset_id", "caller_prompt"), ("downlink_asset_id", "downlink_reply")),
                                              (speak_s or utterance_s(profile), reply_s), strict=True)]
    (source / "corpus.json").write_text(json.dumps(dict(manifest_sha256=VOICE_MANIFEST[1], assets=assets, **config)))
    # It ends on its last reflection, like the pinned rooms. A voice codec would not send silence after it.
    rir = np.zeros(2401)
    rir[[24, 900, 2400]] = 16000, 5000, 2000
    write_wav(source / ROOM, rir)


def grade_capture(source, work, destination):
    """Grade for real, without the speech recognizer and the perceptual models. Keep the captures for assertions."""
    config = pilot_config()
    corpus = json.loads((source / "corpus.json").read_text())
    corpus.update(manifest_sha256=VOICE_MANIFEST[1], **config)
    for asset in corpus.get("assets", ()):
        asset.update(config)
    (source / "corpus.json").write_text(json.dumps(corpus))
    score.grade(source, work, destination)


@unittest.skipUnless(sys.platform == "linux", "requires Linux namespaces")
class Live(Isolated):
    SLOT_POOL = "browser"
    MAX_CAPTURE_CONCURRENCY = 8
    # Cells to capture once for the whole class. Tests may also run their own with `run_cells`.
    CELLS = ()
    # At real-time WebRTC playout, 5.5 s remain after the 500 ms lead and 2 s blackout.
    REPLY_S = 8
    # How long the caller talks. The profile decides if unset.
    SPEAK_S = None
    # Build tools that the adapter also runs its shipped code with.
    RUNTIMES = ()
    GRADE = staticmethod(grade_evidence)

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        if cls.CELLS:
            cls.folders = cls.capture(Path(cls.enterClassContext(tempfile.TemporaryDirectory())), cls.CELLS)

    @classmethod
    # Unscored runs may share the host with each other and with real benchmarks.
    @patch.object(netns, "STEP_LATE_MS", 1000)
    @patch.multiple(run, VOICE_SEEDS=(1,), exclusive=nullcontext, sample=idle_sample)
    def capture(cls, root, cells):
        """Run each cell once and return its evidence directory by cell."""
        # Each cell has its own namespaces, so a one-cell matrix per thread runs them together.
        thread = threading.local()

        def keep_capture(source, work, destination):
            # Keep test-only raw media outside the seed that the runner verifies.
            shutil.copytree(work, thread.folder, ignore=shutil.ignore_patterns("evidence"))
            shutil.copytree(source, thread.folder / "source")
            cls.GRADE(source, work, destination)

        def run_cell(cell):
            thread.cell = cell
            output = root / cell.adapter / cell.profile
            thread.folder = root / "captures" / cell.path
            with live_slot(pool=cls.SLOT_POOL), blame_host():
                try:
                    run.run_voice(output, adapter=cell.adapter)
                except Exception as error:
                    error.add_note(str(cell))
                    raise
            return Path(shutil.copytree(output / cell.path / "1", thread.folder, dirs_exist_ok=True))

        def stamp(cache, source):
            synthetic_corpus(cache, source, thread.cell.profile, cls.REPLY_S, cls.SPEAK_S)

        with (graded_by(keep_capture), built({run.VOICE_ROWS[cell.adapter].executable for cell in cells}, cls.RUNTIMES),
              patch.multiple(run, voice_matrix=lambda: [thread.cell],
                             voice_inputs=fixture_inputs(stamp)),
              ThreadPoolExecutor(min(len(cells), pool_size(cls.SLOT_POOL), cls.MAX_CAPTURE_CONCURRENCY)) as pool):
            return dict(zip(cells, pool.map(run_cell, cells)))

    def run_cells(self, adapter, *profiles):
        """Run each profile once, inside a `judged` test, and return its evidence directory by name."""
        folders = self.capture(self.root, [VoiceCell(adapter, profile) for profile in profiles])
        self.calls += folders.values()
        return {cell.profile: folder for cell, folder in folders.items()}

    def each(self, profile, check):
        """Check the evidence directory, manifest and impairment report of every class cell on this profile."""
        cells = [cell for cell in self.CELLS if cell.profile == profile]
        self.assertTrue(cells)
        for cell in cells:
            folder = self.folders[cell]
            with self.subTest(row=cell.adapter), blame_host([folder]):
                check(folder, self.manifest(folder), self.impairment(folder))

    def manifest(self, folder):
        return json.loads((folder / "adapter.json").read_text())

    def impairment(self, folder):
        return json.loads((folder / "impairment.report.json").read_text())

    def agent_clock(self, folder):
        return agent_clock(folder / "timestamps.json", len(read_wav(folder / "audio.wav")), playout_floor(self.manifest(folder)))

    def track(self, folder, capture):
        """Return each 10 ms source step's latency, or None where it was lost."""
        name, asset = {
            "uplink": ("audio.wav", POLICY["uplink_asset_id"]),
            "downlink": ("downlink.wav", POLICY["downlink_asset_id"]),
        }[capture]
        reference, captured = read_wav(folder / "source" / VOICE_ROLES[asset][1]), read_wav(folder / name)
        clock = (self.agent_clock(folder).heard if capture == "uplink"
                 else _clock(folder / "downlink_timestamps.json", len(captured))[0])
        corpus = json.loads((folder / "source/corpus.json").read_text())
        _, latency = _alignment(reference, captured, clock, corpus)
        matched = [value for value in latency if value is not None]
        self.assertTrue(matched)
        # Shared clocks put every match after its source.
        self.assertGreater(min(matched), 0)
        return latency

    def assert_p2p_signaling(self, manifest, *addresses):
        """Each HTTP exchange must be visible on both ends of the same TCP connection."""
        caller, agent = manifest["signaling"], manifest["agent"]["signaling"]
        self.assertEqual([s["local"].split(":")[0] for s in caller], list(addresses))
        self.assertEqual([s["remote"] for s in caller], [manifest["hop"]["remote"]] * len(addresses))
        self.assertEqual([(s["local"], s["remote"]) for s in caller], [(s["remote"], s["local"]) for s in agent])
        for sockets in (caller, agent):
            times = [s["monotonic_ms"] for s in sockets]
            self.assertEqual(times, sorted(times))

    def assert_cold(self, folder, rtt_ms):
        """The caller talks through the handshake, so its first words are lost."""
        latency = self.track(folder, "uplink")
        first = next(index for index, value in enumerate(latency) if value is not None)
        # ICE and DTLS each wait a round trip before media may leave.
        self.assertGreaterEqual(first * 10, 2 * rtt_ms)

    def assert_rebound(self, folder):
        self.assertEqual(self.impairment(folder)["rebinds"], 1)
        manifest = self.manifest(folder)
        first, *_, last = manifest["agent"]["peer_history"]
        self.assertTrue(first.startswith("10.231.0.1:"))
        self.assertTrue(last.startswith("10.231.0.3:"))
        self.assertEqual(manifest["hop"]["local"], last)
        # The reply starts after the call recovers.
        self.track(folder, "downlink")


@unittest.skipUnless(graded_outages("nat-rebind"), "only Epoch 4 and later grade a call that never recovers")
class StagedRebind(Live):
    """Grade the address change on shipped stacks, whether or not they get over it."""

    REPLY_S = 3
    SPEAK_S = bundle.CALLER_TICKS / 100
    # Hang up this long after the turn instead of what the policy says.
    RECOVERY_MS = None
    GRADE = staticmethod(grade_capture)

    @classmethod
    def setUpClass(cls):
        # The forced hang-up fixture may use a longer turn than the pinned asset.
        if cls.SPEAK_S != bundle.CALLER_TICKS / 100:
            cls.enterClassContext(patch.object(bundle, "CALLER_TICKS", round(cls.SPEAK_S * 100)))
        if cls.RECOVERY_MS is not None:
            cls.enterClassContext(patch.dict(POLICY, recovery_timeout_ms=cls.RECOVERY_MS))
        for target, name, value in (
                (score, "transcribe", dict(text="hello", tokens=[" hello"], timestamps=[0.5])),
                (perceptual, "score_dnsmos", dict.fromkeys(perceptual.DNSMOS)), (audio, "visqol", None)):
            cls.enterClassContext(patch.object(target, name, return_value=value))
        super().setUpClass()

    def judge_each(self, recovers, check=lambda manifest, backend: None):
        """Judge every cell of the class, blaming the host for what it did."""
        for cell in self.CELLS:
            with self.subTest(row=cell.adapter), blame_host([self.folders[cell]]):
                check(*self.judge(cell, recovers))

    def judge(self, cell, recovers):
        """Check one call's evidence and scores, and return its manifest and backend report."""
        folder = self.folders[cell]
        policy = scenario_policy(cell.profile)
        # A resumed run asks exactly this of the evidence it kept.
        run.verify_call(folder, cell, 1, min_latency_budget(policy), latency_budget(policy), diagnostic=True)
        manifest, backend, report = (json.loads((folder / name).read_text())
                                     for name in ("adapter.json", "backend.json", "report.json"))
        outcome = {key: backend[key] for key in ("rebinds", "rebind_ms", "rebind_detected_ms")}
        self.assertEqual(unrecovered(backend, manifest), not recovers, outcome)
        self.assertIs(backend["rebind_verified"], True)
        self.assertAlmostEqual(backend["rebind_ms"], 5000, delta=1000)
        if backend["rebind_detected_ms"] is not None:
            self.assertGreater(backend["rebind_detected_ms"], backend["rebind_ms"] - 100)
        # The first 5 s always arrive.
        self.assertGreater(report["uplink"]["speech_coverage_pct"], 0)
        reply, heard = report["downlink"], len(read_wav(folder / "downlink.wav"))
        timeline = [json.loads(line) for line in (folder / "reply-timeline.jsonl").read_text().splitlines()]
        self.assertEqual(len(timeline), self.REPLY_S * 100)
        if recovers:
            self.assertGreaterEqual(backend["rebinds"], 1)
            self.assertTrue(manifest["agent"]["tts_handoff_ms"])
            self.assertGreater(heard, 0)
            self.assertGreater(reply["speech_coverage_pct"], 0)
            self.assertIsNotNone(manifest["decoder_backend"])
        else:
            self.assertEqual(heard, 0)
            self.assertEqual((reply["speech_coverage_pct"], reply["audio_coverage_pct"], reply["silence_pct"]), (0, 0, 100))
            self.assertIsNone(reply["ttfa_ms"])
            self.assertFalse(any(row["matched"] for row in timeline))
        return manifest, backend
