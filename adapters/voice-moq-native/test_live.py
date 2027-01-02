"""Drive both native MoQ rows through the production runner, namespaces and netem, without ASR or a corpus."""

import json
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
from adapters.voice_live import StagedRebind
from grader.audio import RATE, STEP, locate, read_wav, write_wav
from grader.voice.clock import _clock, agent_clock, playout_floor
from grader.voice import registry
from runner import netns
from runner.build_test_helpers import built
from runner.test_voice import blame_host, fixture_inputs, grade_evidence, graded_by, idle_sample
from runner.voice import run
from runner.voice.matrix import POLICY, VOICE_SWEPT_LATENCY_MS, VoiceCell

ROWS = ("moq-native-direct", "moq-native-relay")
TTS_LONG = "tts-blackout-1500-mid" if registry.SELECTED.number >= 4 else "tts-blackout-2000"
SCENARIOS = ("clean", "cold-connect-200", *(f"blackout-1500-mid-max-{limit}" for limit in VOICE_SWEPT_LATENCY_MS), TTS_LONG,
             *(("nat-rebind",) if registry.SELECTED.number < 4 else ()))


def stamp(_, source):
    """Write band-limited noise, which Opus keeps and no two spans share."""
    source.mkdir()
    # The utterance outlasts the 5 s rotation. At 6x, half the reply remains 833 ms after loss is due.
    for seed, (key, seconds) in enumerate((("uplink_asset_id", 6), ("downlink_asset_id", 16))):
        noise = np.random.default_rng(seed).normal(0, 3000, seconds * RATE)
        write_wav(source / f"{POLICY[key]}.wav", np.clip(np.convolve(noise, np.ones(12) / 4, "same"), -32000, 32000))


def coverage(source, work, key, capture, timestamps):
    """Return the share of 10 ms intervals of the asset found in the capture."""
    reference, played = read_wav(source / f"{POLICY[key]}.wav"), read_wav(work / capture)
    manifest = json.loads((work / "adapter.json").read_text())
    clock = agent_clock(work / timestamps, len(played), playout_floor(manifest)).heard
    matches = locate(reference, played, clock)
    intervals = range(0, len(reference), STEP)
    return 100 * sum(i in matches for i in intervals) / len(intervals)


@unittest.skipUnless(sys.platform == "linux", "requires Linux namespaces")
class Live(unittest.TestCase):
    @classmethod
    @patch.object(netns, "STEP_LATE_MS", 1000)
    def setUpClass(cls):
        folder = tempfile.TemporaryDirectory()
        cls.addClassCleanup(folder.cleanup)
        cls.root = Path(folder.name)
        cells = [VoiceCell(row, scenario) for row in ROWS for scenario in SCENARIOS]
        # Each cell runs in its own namespaces, so a one-cell matrix per thread runs them together.
        thread = threading.local()
        cls.coverage = {}

        def grade(source, work, destination):
            cls.coverage[thread.cell] = {
                "up": coverage(source, work, "uplink_asset_id", "audio.wav", "timestamps.json"),
                "down": coverage(source, work, "downlink_asset_id", "downlink.wav", "downlink_timestamps.json"),
            }
            grade_evidence(source, work, destination)

        def run_cell(cell):
            thread.cell = cell
            with live_slot("native"), blame_host():
                run.run_voice(cls.root / cell.adapter / cell.profile, adapter=cell.adapter)

        # Unscored runs may share the host with each other and with real benchmarks.
        for patcher in (graded_by(grade), patch.multiple(
                run, voice_inputs=fixture_inputs(stamp), sample=idle_sample, exclusive=nullcontext, VOICE_SEEDS=(1,),
                voice_matrix=lambda: [thread.cell])):
            patcher.start()
            cls.addClassCleanup(patcher.stop)
        with (built(run.VOICE_ROWS[name].executable for name in ROWS),
              ThreadPoolExecutor(min(len(cells), pool_size("native"), 8)) as pool):
            list(pool.map(run_cell, cells))

    def folder(self, row, scenario):
        return self.root / row / scenario / VoiceCell(row, scenario).path / "1"

    def each(self, scenario, check):
        for row in ROWS:
            folder = self.folder(row, scenario)
            with self.subTest(row=row), blame_host([folder]):
                check(json.loads((folder / "adapter.json").read_text()),
                      json.loads((folder / "impairment.report.json").read_text()), self.coverage[VoiceCell(row, scenario)])

    def test_clean(self):
        def check(manifest, report, heard):
            for way in ("up", "down"):
                self.assertGreater(heard[way], 0)
                # QUIC framing only adds to the audio that crossed netem.
                self.assertGreater(report["raw"]["raw"][way]["qdisc"]["bytes"], manifest["encoded_bytes"][way])
            self.assertEqual((manifest["transport"], manifest["negotiated_codec"]), ("quic", "opus"))
            self.assertEqual(manifest["topology"], manifest["adapter"].rsplit("-", 1)[1])
            self.assertEqual("moq-relay" in manifest["agent"]["versions"], manifest["topology"] == "relay")
            self.assertEqual(len(manifest["agent"]["peer_history"]), 1)

        self.each("clean", check)

    def test_downlink_blackout_hits_the_reply(self):
        def check(manifest, report, heard):
            self.assertGreaterEqual(report["unsent_share"], 0.5)
            self.assertGreater(heard["down"], 0)

        self.each(TTS_LONG, check)

    def test_max_latency_reaches_the_call(self):
        for budget in VOICE_SWEPT_LATENCY_MS:
            self.each(f"blackout-1500-mid-max-{budget}", lambda manifest, _, heard: (
                self.assertEqual(manifest["max_latency_ms"], budget), self.assertGreater(heard["up"], 0)))

    def test_cold_connect(self):
        self.each("cold-connect-200", lambda manifest, _, heard: (
            self.assertGreater(heard["up"], 0), self.assertEqual(manifest["connects"], 1)))

    @unittest.skipIf(registry.SELECTED.number >= 4, "Epoch 4 covers nat-rebind in StagedRebind")
    def test_rebind_migrates(self):
        def check(manifest, report, heard):
            self.assertEqual(report["rebinds"], 1)
            self.assertEqual(manifest["connects"], 1)
            first, second = manifest["agent"]["peer_history"]
            self.assertTrue(first.startswith("10.231.0.1:") and second.startswith("10.231.0.3:"))
            self.assertEqual(manifest["hop"]["local"], second)
            self.assertGreater(heard["up"], 0)

        self.each("nat-rebind", check)


class NativeStagedRebind(StagedRebind):
    SLOT_POOL = "native"
    CELLS = tuple(VoiceCell(row, "nat-rebind") for row in ROWS)

    def test_a_bound_socket_stays_on_its_dead_address(self):
        def check(manifest, backend):
            self.assertEqual((backend["rebinds"], backend["rebind_detected_ms"], manifest["connects"]), (0, None, 1))
            self.assertIsNone(manifest["decoder_backend"])
            self.assertIsNone(manifest["agent"]["encoder_backend"])

        self.judge_each(False, check)


if __name__ == "__main__":
    unittest.main()
