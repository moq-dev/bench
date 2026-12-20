"""Offline deterministic tests for the voice epoch-1 contract and corpus fixture."""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np

from .audio import read_wav, write_wav
from .stamp import VOICE_ASSETS, fetch, stamp_voice, validate_voice_manifest
from .voice.report import EPOCH, SCHEMA_VERSION, validate
from .voice.rir import score_aec
from .voice.score import _barge_in_metrics, _project_caller_grid, _transcript_words, score_downlink, score_uplink, to_caller_ms


def fixture(length=96_000):
    speech = np.random.default_rng(7).normal(0, 2500, length).astype("<i2")
    pilot = np.random.default_rng(1).choice([-400, 400], (length + 7) // 8).repeat(8)[:length]
    return (speech + pilot).astype("<i2")


class VoiceGolden(unittest.TestCase):
    def test_caller_projection_preserves_gaps_and_bpe_words(self):
        samples = np.full(960, 1000, dtype=np.int16)
        clock = np.r_[np.arange(480, dtype=float) / 48, 20 + np.arange(480, dtype=float) / 48]
        projected = _project_caller_grid(samples, clock, count=1440)
        self.assertGreater(np.mean(projected[:480]), 900)
        self.assertEqual(np.max(np.abs(projected[480:960])), 0)
        self.assertEqual(_transcript_words({"tokens": ["▁hello", "▁wor", "ld"], "timestamps": [0, 0.2, 0.21]}), [("hello", 0), ("world", 200)])
        np.testing.assert_allclose(to_caller_ms([100, 110], [25, 35]), [70, 80])

    def test_barge_in_clock_gap_is_silence(self):
        samples = np.zeros(48_000, dtype=np.int16)
        clock = np.r_[np.arange(4_800, dtype=float) / 48, 300 + np.arange(43_200, dtype=float) / 48]
        samples[:4_800] = 1000
        result = _barge_in_metrics(samples, clock, 0)
        self.assertEqual(result["barge_in_stop_ms"], 100)

    def test_barge_in_stop_and_residual_leak(self):
        samples = np.zeros(48_000, dtype=np.int16)
        samples[4_800:10_560] = 1_000
        samples[16_800:18_240] = 1_000
        clock = np.arange(len(samples), dtype=float) / 48
        result = _barge_in_metrics(samples, clock, 100)
        self.assertAlmostEqual(result["barge_in_stop_ms"], 120, delta=10)
        self.assertGreaterEqual(result["barge_in_post_stop_leak_ms"], 20)
        late = np.zeros(60_000, dtype=np.int16)
        late[4_800:45_600] = 1_000
        late_result = _barge_in_metrics(late, np.arange(len(late), dtype=float) / 48, 100)
        self.assertAlmostEqual(late_result["barge_in_stop_ms"], 850, delta=10)

    def test_synthetic_rir_pass_through_and_cancelled(self):
        far = np.random.default_rng(2).normal(0, 1_000, 48_000).astype(np.int16)
        rir = np.array([1.0], dtype=np.float64)
        passed = score_aec(far, far, rir)
        self.assertAlmostEqual(passed["erle_db"], 0, delta=0.1)
        self.assertGreater(passed["false_barge_in_rate_pct"], 99)
        cancelled = score_aec(far, np.zeros_like(far), rir)
        self.assertGreater(cancelled["erle_db"], 50)
        self.assertEqual(cancelled["false_barge_in_rate_pct"], 0)
        scaled = score_aec(far, far, np.array([32767], dtype=np.int16))
        self.assertAlmostEqual(scaled["erle_db"], 0, delta=0.1)

    def test_aec_false_barge_uses_asr_windows(self):
        far = np.zeros(48_000, dtype=np.int16)
        result = score_aec(
            far,
            np.zeros_like(far),
            np.array([1.0]),
            far_end_only=[True] * 100,
            asr_windows=[{"start_ms": 200, "end_ms": 210, "tokens": ["echo"]}],
        )
        self.assertGreater(result["false_barge_in_rate_pct"], 0)

    def test_clean_prompt_and_schema(self):
        reference = fixture()
        corpus = {"transcript": "August fifteenth eighteen eighty two", "entities": ["August fifteenth", "eighteen eighty two"]}
        result, _ = score_uplink(reference, reference, corpus, hypothesis={"text": corpus["transcript"]})
        self.assertEqual(result["wer"], 0)
        self.assertEqual(result["entity_accuracy_pct"], 100)
        self.assertEqual(result["speech_coverage_pct"], 100)
        report = {"schema_version": SCHEMA_VERSION, "suite": "voice", "epoch": EPOCH, "uplink": result}
        validate(report)

    def test_schema_one_reports_remain_readable(self):
        reference = fixture()
        result, _ = score_uplink(reference, reference, {"transcript": "hello"}, hypothesis={"text": "hello"})
        report = {"schema_version": 1, "suite": "voice", "epoch": EPOCH, "uplink": result}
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

    def test_rebind_dropout_counts_lost_word(self):
        reference = fixture()
        captured = reference.copy()
        captured[30_000:45_000] = 0
        corpus = {
            "transcript": "alpha bravo charlie delta",
            "entities": [],
            "word_timestamps_ms": [250, 750, 1250, 1750],
        }
        result, _ = score_uplink(
            reference,
            captured,
            corpus,
            hypothesis={"text": "alpha charlie delta", "tokens": ["▁alpha", "▁charlie", "▁delta"], "timestamps": [0.2, 1.2, 1.7]},
            metadata={"ip_rebind_ms": 750, "rebind_window_ms": 500},
        )
        self.assertGreaterEqual(result["rebind_words_lost"], 1)
        self.assertGreater(result["rebind_wer"], 0)

    def test_arbitrary_prompt_length_and_clean_pause(self):
        reference = fixture(111_853)
        result, _ = score_uplink(reference, reference, {"transcript": "hello"}, hypothesis="hello")
        self.assertEqual(result["wer"], 0)
        speech = np.random.default_rng(9).normal(0, 2500, 96_000).astype(np.int16)
        speech[24_000:36_000] = 0
        stamped = (speech + np.random.default_rng(1).choice([-400, 400], 12_000).repeat(8)).astype(np.int16)
        result, _ = score_uplink(stamped, stamped, {"transcript": "hello"}, hypothesis="hello")
        self.assertEqual(result["underruns"], 0)
        self.assertEqual(result["silence_pct"], 0)

    def test_rebind_bpe_tokens_are_words(self):
        reference = fixture()
        result, _ = score_uplink(
            reference,
            reference,
            {"transcript": "alpha bravo", "word_timestamps_ms": [250, 750]},
            hypothesis={"text": "alpha bravo", "tokens": ["▁alpha", "▁bra", "vo"], "timestamps": [0.2, 0.7, 0.71]},
            metadata={"ip_rebind_ms": 750, "rebind_window_ms": 500},
        )
        self.assertEqual(result["rebind_words_lost"], 0)
        self.assertEqual(result["rebind_wer"], 0)

    def test_bad_timestamps_fail_loud(self):
        reference = fixture(9_600)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "timestamps.json"
            path.write_text('{"origin_ms": 0, "audio": [{"sample": 1, "capture_ms": 0}]}')
            with self.assertRaises(ValueError):
                score_uplink(reference, reference, {"transcript": "hello"}, timestamps=path, hypothesis="hello")


class VoiceCorpus(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.manifest = {
            "schema_version": 1,
            "suite": "voice",
            "version": "voice-epoch-1",
            "epoch": 1,
            "sample_rate_hz": 48000,
            "channels": 1,
            "sample_format": "pcm_s16le",
            "assets": [],
        }
        self.files = {}
        for asset_id, url, digest in VOICE_ASSETS:
            role = "rir" if asset_id.startswith("rir-") else ("barge_in" if asset_id.startswith("barge-in") else ("downlink_reply" if asset_id.startswith("downlink") else "caller_prompt"))
            path = self.root / f"{asset_id}.wav"
            write_wav(path, np.resize(np.arange(4800, dtype="<i2"), 4800))
            self.files[asset_id] = path
            asset = {"id": asset_id, "url": url, "sha256": digest, "path": f"{asset_id}.wav", "role": role, "sample_rate_hz": 48000, "channels": 1, "sample_format": "pcm_s16le"}
            if role == "caller_prompt":
                asset.update({"transcript": "hello", "entities": ["hello"], "speech_windows_ms": [[0, 100]], "word_timestamps_ms": [50]})
            self.manifest["assets"].append(asset)

    def tearDown(self):
        self.temp.cleanup()

    def test_schema_and_deterministic_pilot(self):
        validate_voice_manifest(self.manifest)
        first, second = self.root / "first", self.root / "second"
        stamp_voice(self.manifest, self.files, first)
        stamp_voice(self.manifest, self.files, second)
        self.assertEqual((first / "corpus.json").read_bytes(), (second / "corpus.json").read_bytes())
        for asset_id, _, _ in VOICE_ASSETS:
            self.assertEqual((first / f"{asset_id}.wav").read_bytes(), (second / f"{asset_id}.wav").read_bytes())
        stamped = json.loads((first / "corpus.json").read_text())
        self.assertEqual(stamped["schema_version"], 1)
        self.assertEqual(stamped["pilot_amplitude"], 400)
        self.assertEqual(stamped["pilot_seed"], 1)
        self.assertNotIn("stamped_path", stamped["assets"][0])
        self.assertEqual(abs(read_wav(first / "caller-turn-01.wav")[0]), 400)
        self.assertEqual(read_wav(first / "rir-small-room.wav")[0], 0)

    def test_rejects_bad_format_and_digest(self):
        bad = dict(self.manifest)
        bad["channels"] = 2
        with self.assertRaises(ValueError):
            validate_voice_manifest(bad)
        cache = self.root / "cache"
        cache.mkdir()
        digest = "0" * 64
        (cache / digest).write_bytes(b"wrong")
        with self.assertRaises(ValueError):
            fetch(cache, ("https://invalid.example/asset", digest))

    def test_stamped_fixture_grades_end_to_end(self):
        first = self.root / "fixture"
        stamp_voice(self.manifest, self.files, first)
        capture = self.root / "capture"
        capture.mkdir()
        write_wav(capture / "audio.wav", read_wav(first / "caller-turn-01.wav"))
        (capture / "metadata.json").write_text('{"uplink_asset_id": "caller-turn-01"}')
        with patch("grader.voice.score.transcribe", return_value={"text": "hello", "tokens": [], "timestamps": []}):
            from .voice.score import grade

            output = self.root / "nested" / "result"
            grade(first, capture, output)
        self.assertTrue((output / "report.json").is_file())
        self.assertTrue((output / "comparison.mp4").is_file())
        self.assertEqual({path.name for path in output.iterdir()}, {"report.json", "transcript.json", "voice-timeline.jsonl", "conversation.wav", "comparison.mp4"})

    def test_stamped_fixture_grades_aec_end_to_end(self):
        first = self.root / "fixture-aec"
        stamp_voice(self.manifest, self.files, first)
        capture = self.root / "capture-aec"
        capture.mkdir()
        microphone = read_wav(first / "caller-turn-01.wav")
        microphone = np.concatenate([np.zeros(len(microphone) // 2, dtype=np.int16), microphone[len(microphone) // 2:]])
        write_wav(capture / "audio.wav", microphone)
        render = np.concatenate([microphone[:len(microphone) // 2] + 1000, np.zeros(len(microphone) - len(microphone) // 2, dtype=np.int16)])
        write_wav(capture / "downlink.wav", render)
        (capture / "downlink_timestamps.json").write_text(json.dumps({"origin_ms": 0, "audio": [{"sample": 0, "capture_ms": 0}]}))
        (capture / "metadata.json").write_text(json.dumps({
            "uplink_asset_id": "caller-turn-01",
            "scenario": "aec",
            "render_tap": True,
            "rir_asset_id": "rir-small-room",
            "downlink_asset_id": "downlink-reply-01",
            "enr_db": 0,
        }))
        with patch("grader.voice.score.transcribe", return_value={"text": "hello", "tokens": [], "timestamps": []}):
            from .voice.score import grade

            output = self.root / "nested-aec" / "result"
            grade(first, capture, output)
        report = json.loads((output / "report.json").read_text())
        self.assertIn("aec", report)
        self.assertEqual(report["aec"]["double_talk_wer"], 0)


if __name__ == "__main__":
    unittest.main()
