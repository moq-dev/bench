"""Offline deterministic tests for the voice epoch-1 contract."""

import tempfile
import unittest
from pathlib import Path

import numpy as np

from . import audio
from .voice.report import validate
from .voice.score import score_downlink, score_uplink


def fixture(length=96_000):
    speech = np.random.default_rng(7).normal(0, 2500, length).astype("<i2")
    pilot = np.random.default_rng(1).choice([-400, 400], (length + 7) // 8).repeat(8)[:length]
    return (speech + pilot).astype("<i2")


class VoiceGolden(unittest.TestCase):
    def test_clean_prompt_and_schema(self):
        reference = fixture()
        corpus = {"transcript": "August fifteenth eighteen eighty two", "entities": ["August fifteenth", "eighteen eighty two"]}
        result, _ = score_uplink(reference, reference, corpus, hypothesis={"text": corpus["transcript"]})
        self.assertEqual(result["wer"], 0)
        self.assertEqual(result["entity_accuracy_pct"], 100)
        self.assertEqual(result["speech_coverage_pct"], 100)
        report = {"schema_version": 1, "suite": "voice", "epoch": 1, **result}
        validate(report)

    def test_blackout_loses_coverage_and_entity(self):
        reference = fixture()
        captured = reference.copy()
        captured[24_000:48_000] = 0
        corpus = {"transcript": "percy van would not come back in six weeks", "entities": ["six weeks"]}
        result, _ = score_uplink(reference, captured, corpus, hypothesis={"text": "percy van would not come back"})
        self.assertLess(result["speech_coverage_pct"], 100)
        self.assertLess(result["entity_accuracy_pct"], 100)

    def test_tts_stall_counts_underrun(self):
        reference = fixture(48_000)
        captured = reference.copy()
        captured[19_200:28_800] = 0
        with tempfile.TemporaryDirectory() as directory:
            result, _ = score_downlink(reference, captured, 70 + np.arange(len(captured)) / 48, Path(directory))
        self.assertGreaterEqual(result["underruns"], 1)
        self.assertGreater(result["silence_pct"], 0)

    def test_bad_timestamps_fail_loud(self):
        reference = fixture(9_600)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "timestamps.json"
            path.write_text('{"origin_ms": 0, "audio": [{"sample": 1, "capture_ms": 0}]}')
            with self.assertRaises(ValueError):
                score_uplink(reference, reference, {"transcript": "hello"}, timestamps=path, hypothesis="hello")


if __name__ == "__main__":
    unittest.main()
