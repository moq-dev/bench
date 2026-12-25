"""Drive a Voice adapter through the real two-netns runner on synthetic speech.

Nothing here is scored: the tests check transport, evidence and captures
without the corpus download or the speech recognizer.
"""

import json
import shutil
import sys
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from unittest.mock import patch

import numpy as np

from grader.audio import RATE, read_wav, write_wav
from grader.stamp import pilot
from grader.voice.report import EVIDENCE
from grader.voice.score import _active_steps, _activity, _alignment, _clock, _speech_coverage
from runner.test_voice import Isolated, blame_host, compilers, good_report, graded_by
from runner.voice import run
from runner.voice.matrix import AEC, POLICY, VoiceCell

# The utterance must outlast the 5 s address rotation.
CLIPS = ((POLICY["uplink_asset_id"], 6.5), (POLICY["downlink_asset_id"], 4.5))


def synthetic_corpus(cache, source):
    """Write syllable-like noise bursts under the pinned asset IDs."""
    source.mkdir()
    noise = np.random.default_rng(3)
    assets = []
    for asset_id, seconds in CLIPS:
        count = int(seconds * RATE)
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
    for name in EVIDENCE[1:]:
        (destination / name).write_bytes(b"test-only")
    # The runner moves its own evidence in after grading.
    for name in ("profile.toml", "adapter.json", "backend.json", "host.jsonl", "wire_bytes_series.jsonl", "impairment.report.json", "presentation.json"):
        (destination / name).unlink()


@unittest.skipUnless(sys.platform == "linux", "requires Linux namespaces")
class Live(Isolated):
    @patch.object(run, "stamp_voice_from_cache", synthetic_corpus)
    @graded_by(keep_capture)
    @patch.object(run, "VOICE_SEEDS", (1,))
    @patch.object(run, "exclusive", nullcontext)
    def run_cells(self, adapter, *profiles):
        """Run each profile once, inside a `judged` test, and return its evidence directory by name."""
        # Each cell has its own namespaces, so a one-cell matrix per thread runs them together.
        thread = threading.local()

        def run_cell(profile):
            thread.cell = VoiceCell(adapter, profile)
            output = self.root / profile
            with blame_host():
                run.run_voice(output, adapter=adapter)
            return output / thread.cell.path / "1"

        with patch.object(run, "voice_matrix", lambda: [thread.cell]), ThreadPoolExecutor(len(profiles)) as pool:
            folders = dict(zip(profiles, pool.map(run_cell, profiles)))
        self.calls += folders.values()
        for folder in folders.values():
            self.assertEqual(compilers(folder), set())
        return folders

    def manifest(self, folder):
        return json.loads((folder / "adapter.json").read_text())

    def track(self, folder, capture):
        """Return which 10 ms source steps are speech, and each step's latency or None."""
        name, asset, clock = {
            "uplink": ("audio.wav", POLICY["uplink_asset_id"], "timestamps.json"),
            "downlink": ("downlink.wav", POLICY["downlink_asset_id"], "downlink_timestamps.json"),
        }[capture]
        reference, captured = read_wav(folder / "source" / f"{asset}.wav"), read_wav(folder / name)
        _, latency = _alignment(reference, captured, _clock(folder / clock, len(captured))[0], {})
        matched = [value for value in latency if value is not None]
        # Shared clocks put every match after its source and within the drain.
        self.assertGreater(min(matched), 0)
        self.assertLess(max(matched), 2000)
        return _active_steps(_activity(reference)), latency

    def coverage(self, folder, capture):
        """Return the speech coverage the Clean gate scores."""
        return _speech_coverage(*self.track(folder, capture))

    def assert_cold(self, folder, rtt_ms):
        """The caller talks through the handshake, so its first words are lost."""
        _, latency = self.track(folder, "uplink")
        first = next(index for index, value in enumerate(latency) if value is not None)
        # ICE and DTLS each wait a round trip before media may leave.
        self.assertGreaterEqual(first * 10, 2 * rtt_ms)

    def assert_rebound(self, folder):
        report = json.loads((folder / "impairment.report.json").read_text())
        self.assertEqual(report["rebinds"], 1)
        manifest = self.manifest(folder)
        first, *_, last = manifest["agent"]["peer_history"]
        self.assertTrue(first.startswith("10.231.0.1:"))
        self.assertTrue(last.startswith("10.231.0.3:"))
        self.assertEqual(manifest["hop"]["local"], last)
        # The reply starts after the call recovers.
        self.assertGreaterEqual(self.coverage(folder, "downlink"), POLICY["min_speech_coverage_pct"])
