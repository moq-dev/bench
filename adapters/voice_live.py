"""Drive a Voice adapter through the real two-netns runner on synthetic speech.

Nothing here is scored: the tests check transport, evidence and captures
without the corpus download or the speech recognizer.
"""

import json
import shutil
import sys
import unittest
from unittest.mock import patch

import numpy as np

from grader import audio
from grader.audio import RATE, read_wav, write_wav
from grader.stamp import pilot
from runner.test_voice import Isolated, good_report
from runner.voice import run
from runner.voice.matrix import AEC, POLICY, VoiceCell

SECONDS = 3


def synthetic_corpus(cache, source):
    """Write syllable-like noise bursts under the pinned asset IDs."""
    source.mkdir()
    noise = np.random.default_rng(3)
    count = SECONDS * RATE
    assets = []
    for asset_id in (POLICY["uplink_asset_id"], POLICY["downlink_asset_id"]):
        syllables = np.abs(np.sin(np.arange(count) * np.pi * 3 / RATE))
        speech = np.convolve(noise.normal(0, 9000, count), np.hanning(24) / 12, "same") * syllables
        write_wav(source / f"{asset_id}.wav", np.clip(speech + pilot(count), -32768, 32767))
        assets.append({"id": asset_id, "path": f"{asset_id}.wav"})
    rir = np.zeros(4800)
    rir[[24, 900, 2400]] = 16000, 5000, 2000
    write_wav(source / "rir.wav", rir)
    assets.append({"id": AEC["rir_asset_id"], "path": "rir.wav"})
    (source / "corpus.json").write_text(json.dumps({"assets": assets}))


def keep_capture(source, work, destination):
    """Stand in for the grader, keeping the captures for assertions."""
    shutil.copytree(work, destination)
    shutil.copytree(source, destination / "source")
    report = {**good_report(), "scenario": json.loads((work / "metadata.json").read_text())["scenario"]}
    (destination / "report.json").write_text(json.dumps(report))
    for name in ("voice-timeline.jsonl", "transcript.json", "conversation.wav", "comparison.mp4"):
        (destination / name).write_bytes(b"test-only")
    # The runner moves its own evidence in after grading.
    for name in ("profile.toml", "adapter.json", "backend.json", "host.jsonl", "wire_bytes_series.jsonl", "impairment.report.json"):
        (destination / name).unlink()


@unittest.skipUnless(sys.platform == "linux", "requires Linux namespaces")
class Live(Isolated):
    @patch.object(run, "stamp_voice_from_cache", synthetic_corpus)
    @patch.object(run, "grade", keep_capture)
    @patch.object(run, "VOICE_SEEDS", (1,))
    def run_cells(self, adapter, *profiles):
        """Run each profile once and return its evidence directory by name."""
        cells = [VoiceCell(adapter, profile) for profile in profiles]
        output = self.root / "output"
        with patch.object(run, "voice_matrix", return_value=cells):
            run.run_voice(output, adapter=adapter)
        return {cell.profile: output / cell.path / "1" for cell in cells}

    def manifest(self, folder):
        return json.loads((folder / "adapter.json").read_text())

    def coverage(self, folder, capture):
        """Return the percentage of 10 ms source steps found in a capture."""
        name, asset, clock = {
            "uplink": ("audio.wav", POLICY["uplink_asset_id"], "timestamps.json"),
            "downlink": ("downlink.wav", POLICY["downlink_asset_id"], "downlink_timestamps.json"),
        }[capture]
        reference, captured = read_wav(folder / "source" / f"{asset}.wav"), read_wav(folder / name)
        times = json.loads((folder / clock).read_text())
        starts = np.array([block["sample"] for block in times["audio"]])
        at = np.array([block["capture_ms"] for block in times["audio"]]) - times["origin_ms"]
        index = np.searchsorted(starts, np.arange(len(captured)), "right") - 1
        played = at[index] + (np.arange(len(captured)) - starts[index]) / 48
        self.assertTrue((np.diff(played) > 0).all())
        matches = audio.locate(reference, captured, played)
        latency = [played[position] - sample / 48 for sample, position in matches.items()]
        # Shared clocks put every match after its source and within the drain.
        self.assertGreater(min(latency), 0)
        self.assertLess(max(latency), 2000)
        return 100 * len(matches) / (len(reference) // audio.STEP)

    def assert_rebound(self, folder):
        report = json.loads((folder / "impairment.report.json").read_text())
        self.assertEqual(report["rebinds"], 1)
        manifest = self.manifest(folder)
        first, *_, last = manifest["agent"]["peer_history"]
        self.assertTrue(first.startswith("10.231.0.1:"))
        self.assertTrue(last.startswith("10.231.0.3:"))
        self.assertEqual(manifest["hop"]["local"], last)
