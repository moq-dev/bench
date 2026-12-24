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

from grader.audio import RATE, STEP, locate, read_wav, write_wav
from grader.voice.score import _clock
from runner.test_voice import blame_host, good_report, idle_sample
from runner.voice import run
from runner.voice.matrix import POLICY, VoiceCell

ROWS = ("moq-native-direct", "moq-native-relay")
SCENARIOS = ("clean", "cold-connect-200", "pareto-1500-150", "pareto-1500-3000", "tts-blackout-2000", "nat-rebind")


def stamp(_, source):
    """Write band-limited noise, which Opus keeps and no two spans share."""
    source.mkdir()
    # The utterance outlasts the 5 s address rotation, and the reply is the 8 s burst lookahead must hold.
    for seed, (key, seconds) in enumerate((("uplink_asset_id", 6), ("downlink_asset_id", 8))):
        noise = np.random.default_rng(seed).normal(0, 3000, seconds * RATE)
        write_wav(source / f"{POLICY[key]}.wav", np.clip(np.convolve(noise, np.ones(12) / 4, "same"), -32000, 32000))
    (source / "corpus.json").write_text(json.dumps({"assets": [
        {"id": POLICY[key], "path": f"{POLICY[key]}.wav"} for key in ("uplink_asset_id", "downlink_asset_id")]}))


def coverage(source, work, key, capture, timestamps):
    """Return the share of 10 ms intervals of the asset found in the capture."""
    reference, played = read_wav(source / f"{POLICY[key]}.wav"), read_wav(work / capture)
    clock, _ = _clock(work / timestamps, len(played))
    matches = locate(reference, played, clock)
    intervals = range(0, len(reference), STEP)
    return 100 * sum(i in matches for i in intervals) / len(intervals)


def grade(source, work, destination):
    destination.mkdir(parents=True)
    report = {**good_report(), "scenario": json.loads((work / "metadata.json").read_text())["scenario"]}
    (destination / "report.json").write_text(json.dumps(report))
    (destination / "coverage.json").write_text(json.dumps({
        "up": coverage(source, work, "uplink_asset_id", "audio.wav", "timestamps.json"),
        "down": coverage(source, work, "downlink_asset_id", "downlink.wav", "downlink_timestamps.json"),
    }))
    for name in ("voice-timeline.jsonl", "transcript.json", "conversation.wav", "comparison.mp4"):
        (destination / name).write_bytes(b"test-only")


@unittest.skipUnless(sys.platform == "linux", "requires Linux namespaces")
class Live(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        folder = tempfile.TemporaryDirectory()
        cls.addClassCleanup(folder.cleanup)
        cls.root = Path(folder.name)
        cells = [VoiceCell(row, scenario) for row in ROWS for scenario in SCENARIOS]
        # Each cell runs in its own namespaces, so a one-cell matrix per thread runs them together.
        thread = threading.local()

        def run_cell(cell):
            thread.cell = cell
            with blame_host():
                run.run_voice(cls.root / cell.adapter / cell.profile, adapter=cell.adapter)

        # Unscored runs may share the host with each other and with real benchmarks.
        for name, value in (("stamp_voice_from_cache", stamp), ("grade", grade), ("sample", idle_sample),
                            ("exclusive", nullcontext), ("VOICE_SEEDS", (1,)), ("voice_matrix", lambda: [thread.cell])):
            patcher = patch.object(run, name, value)
            patcher.start()
            cls.addClassCleanup(patcher.stop)
        # Build before the cells race to, and outside the namespaces, which have no network.
        run.subprocess.run([run.executable(ROWS[0]), "--help"], check=True, capture_output=True)
        with ThreadPoolExecutor(len(cells)) as pool:
            list(pool.map(run_cell, cells))

    def folder(self, row, scenario):
        return self.root / row / scenario / VoiceCell(row, scenario).path / "1"

    def each(self, scenario, check):
        for row in ROWS:
            folder = self.folder(row, scenario)
            with self.subTest(row=row), blame_host([folder]):
                check(*(json.loads((folder / name).read_text())
                        for name in ("adapter.json", "impairment.report.json", "coverage.json")))

    def test_clean(self):
        def check(manifest, report, heard):
            for way in ("up", "down"):
                self.assertGreaterEqual(heard[way], POLICY["min_speech_coverage_pct"])
                # QUIC framing only adds to the audio that crossed netem.
                self.assertGreater(report["raw"]["raw"][way]["qdisc"]["bytes"], manifest["encoded_bytes"][way])
            self.assertEqual((manifest["transport"], manifest["negotiated_codec"]), ("quic", "opus"))
            self.assertEqual(manifest["topology"], manifest["adapter"].rsplit("-", 1)[1])
            self.assertEqual("moq-relay" in manifest["agent"]["versions"], manifest["topology"] == "relay")
            self.assertEqual(len(manifest["agent"]["peer_history"]), 1)

        self.each("clean", check)

    def test_burst_plays_through_a_blackout(self):
        def check(manifest, report, heard):
            self.assertGreaterEqual(report["unsent_share"], 0.5)
            self.assertGreaterEqual(heard["down"], POLICY["min_speech_coverage_pct"])
            self.assertEqual((manifest["skips"], manifest["trimmed_ms"]), (0, 0))

        self.each("tts-blackout-2000", check)

    def test_max_latency_trades_speech_for_delay(self):
        lost, kept = {}, {}
        self.each("pareto-1500-150", lambda manifest, _, heard: lost.update({manifest["topology"]: heard["up"]}))
        self.each("pareto-1500-3000", lambda manifest, _, heard: kept.update({manifest["topology"]: heard["up"]}))
        for row in ROWS:
            hop = row.rsplit("-", 1)[1]
            with blame_host([self.folder(row, f"pareto-1500-{budget}") for budget in (150, 3000)]):
                # The small budget gives up most of the 1.5 s blackout, and the large one recovers it.
                self.assertLess(lost[hop], 90)
                self.assertGreaterEqual(kept[hop], POLICY["min_speech_coverage_pct"])

    def test_cold_connect(self):
        # The caller is already talking, so only the handshake's worth of speech may be missing.
        self.each("cold-connect-200", lambda manifest, _, heard: (
            self.assertGreater(heard["up"], 85), self.assertEqual(manifest["connects"], 1)))

    def test_rebind_reconnects(self):
        def check(manifest, report, heard):
            self.assertEqual(report["rebinds"], 1)
            first, second = manifest["agent"]["peer_history"]
            self.assertTrue(first.startswith("10.231.0.1:") and second.startswith("10.231.0.3:"))
            self.assertEqual(manifest["hop"]["local"], second)
            # The new connection resumes the broadcast, so no speech is lost.
            self.assertGreaterEqual(heard["up"], POLICY["min_speech_coverage_pct"])

        self.each("nat-rebind", check)


if __name__ == "__main__":
    unittest.main()
