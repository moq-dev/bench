"""Offline deterministic tests for the voice epoch-1 contract and corpus fixture."""

import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

import numpy as np

from .audio import read_wav, write_wav
from .stamp import VOICE_ASSETS, fetch, stamp_voice, validate_voice_manifest
from .voice import calibrate, model
from .voice.report import EPOCH, SCHEMA_VERSION, SUPPORTED_SCHEMA_VERSIONS, validate
from .voice.model import ASR_MODEL_SHA256
from .voice.normalize import TEXT_NORMALIZER_VERSION, normalize, normalize_aligned
from .voice.rir import convolve_rir, derive_masks, score_aec, synthesize_echo
from .voice.score import _barge_in_metrics, _double_talk_text, _entity_accuracy, _project_caller_grid, _rebind_scores, _transcript_words, _word_times, grade, score_downlink, score_uplink, to_caller_ms, word_error_rate


def fixture(length=96_000):
    speech = np.random.default_rng(7).normal(0, 2500, length).astype("<i2")
    pilot = np.random.default_rng(1).choice([-400, 400], (length + 7) // 8).repeat(8)[:length]
    return (speech + pilot).astype("<i2")


class VoiceGolden(unittest.TestCase):
    def test_spoken_normalization_context_and_negatives(self):
        self.assertEqual(normalize("August 15, 1882"), normalize("August fifteenth eighteen eighty two"))
        self.assertEqual(normalize("fourth 21st 1905 2026"), ["fourth", "twenty", "first", "nineteen", "oh", "five", "twenty", "twenty", "six"])
        self.assertEqual(normalize("15 weeks 1,882 Pearl St. St. Paul's"), ["fifteen", "weeks", "one", "thousand", "eight", "hundred", "eighty", "two", "pearl", "street", "saint", "paul's"])
        for raw, spoken in (
            ("I'd stay with Percy, Van wouldn't.", "i'd stay with percy van wouldn't"),
            ("thirty-six hours until the 4th of February", "thirty six hours until the fourth of february"),
            ("St. Paul's in 1519 and again in 1523", "saint paul's in fifteen nineteen and again in fifteen twenty three"),
            ("Mr. Mrs. Dr. Prof. Jr. Sr.", "mister missus doctor professor junior senior"),
            ("1900 2005 2020", "nineteen hundred two thousand five twenty twenty"),
        ):
            self.assertEqual(normalize(raw), spoken.split())
        for expected, wrong in (
            ("August 15, 1882", "August 16, 1882"), ("August 15, 1882", "August 15, 1883"),
            ("fourth of February", "5th of February"), ("1519", "1529"),
            ("thirty-six hours", "twenty six hours"), ("six weeks", "five weeks"),
            ("Van", "Fan"), ("Percy", "Mercy"), ("Paul's", "Saul's"), ("Pearl", "Burl"),
        ):
            with self.subTest(wrong=wrong):
                self.assertGreater(word_error_rate(expected, wrong), 0)
                self.assertEqual(_entity_accuracy([expected, {"text": expected}], wrong), 0)

    def test_written_context_survives_timestamp_alignment(self):
        for raw, spoken in (
            ("$1882", "one thousand eight hundred eighty two"),
            ("$1500 $1", "one thousand five hundred one"),
            ("£1900", "one thousand nine hundred"),
            ("€2026", "two thousand twenty six"),
            ("1,000th", "one thousandth"),
            ("Pearl St. is closed", "pearl street is closed"),
            ("Pearl St. today", "pearl street today"),
            ("Main St., Boston", "main street boston"),
            ("Main St, Boston", "main street boston"),
            ("123 Main St 10th floor", "one hundred twenty three main street tenth floor"),
            ("Oak Dr. is closed", "oak drive is closed"),
            ("Dr. Smith", "doctor smith"),
            ("St. Paul's", "saint paul's"),
            ("In August, 15 people", "in august fifteen people"),
        ):
            with self.subTest(raw=raw):
                self.assertEqual(normalize(raw), spoken.split())
                self.assertEqual([word for group in normalize_aligned(raw.split()) for word in group], spoken.split())

    def test_normalized_corpus_must_match_raw_transcript(self):
        with self.assertRaises(ValueError):
            score_uplink(fixture(), fixture(), {"transcript": "August 15", "normalized_transcript": "August 16"}, hypothesis="August 15")

    def test_timestamp_expansion_in_rebind_and_double_talk(self):
        asset = dict(transcript="August 21, 1882 today", entities=["1882", "today"])
        reference = fixture(48_000)
        words, _ = _transcript_words(
            dict(text=asset["transcript"], tokens=["▁August", "▁21,", "▁18", "82", "▁today"],
                 timestamps=[0.1, 0.2, 0.6, 0.61, 0.9]),
            np.arange(len(reference), dtype=float) / 48,
        )
        onsets = [100, 200, 200, 600, 600, 600, 900]
        spoken = "august twenty first eighteen eighty two today".split()
        self.assertEqual(words, list(zip(spoken, onsets)))
        near = np.ones(100, dtype=bool)
        talk = np.arange(100) == 60
        latency = [0] * 100
        latency[60] = None
        for stamps in ([100, 200, 600, 900], onsets):
            with self.subTest(stamps=stamps):
                asset["word_timestamps_ms"] = stamps
                self.assertEqual(_word_times(asset, len(spoken), 1000), onsets)
                self.assertEqual(_rebind_scores(asset["transcript"], latency, reference, 600, {}, asset, words), (3, 0))
                self.assertEqual(_double_talk_text(asset, words, near, talk), (0, 100))
                self.assertEqual(_double_talk_text(asset, [], near, talk), (1, 0))
        with self.assertRaisesRegex(ValueError, "must match"):
            _word_times(dict(asset, word_timestamps_ms="bad"), len(spoken), 1000)
        asset["word_timestamps_ms"] = [100, 200, 600]
        with self.assertRaisesRegex(ValueError, "must match"):
            _rebind_scores(asset["transcript"], latency, reference, 600, {}, asset, words)
        with self.assertRaisesRegex(ValueError, "must match"):
            _double_talk_text(asset, words, near, talk)

    def test_caller_projection_preserves_gaps_and_bpe_words(self):
        samples = np.full(960, 1000, dtype=np.int16)
        clock = np.r_[np.arange(480, dtype=float) / 48, 20 + np.arange(480, dtype=float) / 48]
        projected = _project_caller_grid(samples, clock, count=1440)
        self.assertGreater(np.mean(projected[:480]), 900)
        self.assertEqual(np.max(np.abs(projected[480:960])), 0)
        result = dict(text="hello world", tokens=["▁hello", "▁wor", "ld"], timestamps=[0, 0.01, 0.015])
        caller = to_caller_ms(clock + 70, {0: 0, 960: 480})
        self.assertEqual(_transcript_words(result, caller), ([("hello", 0), ("world", 20)], {0, 2}))
        np.testing.assert_array_equal(to_caller_ms(clock, {}), clock)

    def test_barge_in_clock_gap_is_silence(self):
        samples = np.zeros(48_000, dtype=np.int16)
        clock = np.r_[np.arange(4_800, dtype=float) / 48, 300 + np.arange(43_200, dtype=float) / 48]
        samples[:4_800] = 1000
        result, _ = _barge_in_metrics(samples, clock, 0)
        self.assertEqual(result["barge_in_stop_ms"], 100)

    def test_barge_in_stop_and_residual_leak(self):
        samples = np.zeros(48_000, dtype=np.int16)
        samples[4_800:10_560] = 1_000
        samples[16_800:18_240] = 1_000
        clock = np.arange(len(samples), dtype=float) / 48
        result, _ = _barge_in_metrics(samples, clock, 100)
        self.assertAlmostEqual(result["barge_in_stop_ms"], 120, delta=10)
        self.assertGreaterEqual(result["barge_in_post_stop_leak_ms"], 20)
        late = np.zeros(60_000, dtype=np.int16)
        late[4_800:45_600] = 1_000
        late_result, _ = _barge_in_metrics(late, np.arange(len(late), dtype=float) / 48, 100)
        self.assertAlmostEqual(late_result["barge_in_stop_ms"], 850, delta=10)

    def test_synthetic_rir_delay_and_active_power(self):
        render = np.repeat([1000, 0, 1000, 0, 0], 480)
        near = np.repeat([0, 0, 0, 2000, 0], 480)
        rir = np.array([8192, 4096], dtype=np.int16)
        expected = np.pad(np.convolve(render, [0.25, 0.125]), (480, 0))
        np.testing.assert_allclose(convolve_rir(render, rir, 10), expected, atol=1e-10)
        for gain in (1.0, 0.001):
            echo = synthesize_echo(render, np.array([gain]), 10, near, 0)
            np.testing.assert_allclose(echo, np.roll(render, 480) * 2, atol=1e-9)
            _, far, talk = derive_masks(near, echo)
            passed, _ = score_aec(echo, echo, far, talk, set())
            self.assertAlmostEqual(passed["erle_db"], 0)
            self.assertEqual(passed["false_barge_in_rate_pct"], 100)
            cancelled, _ = score_aec(echo, near, far, talk, set())
            self.assertGreater(cancelled["erle_db"], 50)
            self.assertEqual(cancelled["false_barge_in_rate_pct"], 0)

    def test_adjacent_speech_is_not_double_talk(self):
        near = np.repeat([1000, 0], 480)
        with self.assertRaisesRegex(ValueError, "double-talk"):
            derive_masks(near, near[::-1])

    def test_clean_prompt_and_schema(self):
        reference = fixture()
        corpus = {"transcript": "August fifteenth eighteen eighty two", "entities": ["August fifteenth", "eighteen eighty two"]}
        result, _ = score_uplink(reference, reference, corpus, hypothesis={"text": corpus["transcript"]})
        self.assertEqual(result["wer"], 0)
        self.assertEqual(result["entity_accuracy_pct"], 100)
        self.assertEqual(result["speech_coverage_pct"], 100)
        report = {"schema_version": SCHEMA_VERSION, "suite": "voice", "epoch": EPOCH, "uplink": result}
        self.assertNotIn("text_normalizer_version", result)
        self.assertNotIn("asr_model_sha256", result)
        validate(dict(report, text_normalizer_version=TEXT_NORMALIZER_VERSION, asr_model_sha256=ASR_MODEL_SHA256))

    def test_all_prior_schema_versions_remain_readable(self):
        self.assertEqual((SCHEMA_VERSION, EPOCH), (6, 1))
        self.assertEqual(SUPPORTED_SCHEMA_VERSIONS, (1, 2, 3, 4, 5, 6))
        section = dict(speech_coverage_pct=100, audio_coverage_pct=100, silence_pct=0, underruns=0)
        report = dict(suite="voice", epoch=1, uplink=section)
        for version in (1, 2, 3):
            with self.subTest(version=version):
                validate(dict(report, schema_version=version))
        with self.assertRaisesRegex(ValueError, "text_normalizer_version"):
            validate(dict(report, schema_version=4))
        with self.assertRaisesRegex(ValueError, "asr_model_sha256"):
            validate(dict(report, schema_version=4, text_normalizer_version=1, asr_model_sha256="invalid"))
        provenance = dict(text_normalizer_version=1, asr_model_sha256=ASR_MODEL_SHA256)
        with self.assertRaisesRegex(ValueError, "text_normalizer_version"):
            validate(dict(report, schema_version=4, uplink=dict(section, **provenance)))
        for version in (4, 5, 6):
            validate(dict(report, schema_version=version, **provenance))
        for version in (0, -1, True, 2, 99):
            with self.subTest(version=version), self.assertRaisesRegex(ValueError, "text_normalizer_version"):
                validate(dict(report, schema_version=4, text_normalizer_version=version, asr_model_sha256=ASR_MODEL_SHA256))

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

    TAILS = (6460, 7970, 6080, 8090, 8010, 6900)

    def tail_fixture(self, ms, extra=0):
        """Return speech with a quiet ending, the known pilot, and their sum."""
        length = ms * 48 + extra
        speech = np.random.default_rng(7).normal(0, 2500, length).astype(np.int16)
        speech[-(length % 4800 or 4800) // 2:] //= 50
        pilot = np.random.default_rng(1).choice([-400, 400], (length + 7) // 8).repeat(8)[:length]
        return speech, pilot, (speech + pilot).astype(np.int16)

    def uplink(self, stamped, capture, corpus=None, **metadata):
        return score_uplink(stamped, capture, corpus or {"transcript": "hello"}, metadata=metadata,
                            hypothesis=dict(text="hello", tokens=["▁hello"], timestamps=[0]))

    def test_partial_block_cancels_exactly(self):
        for ms, extra in [*((ms, 0) for ms in self.TAILS), (6460, 1), (6460, 479), (6400, 240), (110, 3)]:
            with self.subTest(ms=ms, extra=extra):
                speech, pilot, stamped = self.tail_fixture(ms, extra)
                scores, details = self.uplink(stamped, np.pad(stamped, (960, 960)))
                clean = details["clean"][960:-960]
                np.testing.assert_array_equal(clean, speech)
                self.assertEqual(details["latency_ms"], [20.0] * (ms // 10))
                self.assertEqual(scores["audio_coverage_pct"], 100)
                tail = slice(-(len(stamped) % 4800 or 4800), None)
                correlation = clean[tail] @ pilot[tail] / (np.linalg.norm(clean[tail].astype(float)) * np.linalg.norm(pilot[tail]))
                # Independent noise averages out over the 8-sample chips.
                self.assertLess(abs(correlation), 4 / np.sqrt(len(clean[tail]) / 8))

    def test_partial_block_fitted_gain(self):
        for ms in self.TAILS:
            with self.subTest(ms=ms):
                speech, pilot, stamped = self.tail_fixture(ms)
                capture = np.rint(stamped * 0.5).astype(np.int16)
                clean = self.uplink(stamped, capture, scenario="aec")[1]["clean"]
                tail = len(stamped) // 4800 * 4800
                for start in range(tail, len(stamped), 480):
                    step = slice(start, start + 480)
                    expected, *_ = np.linalg.lstsq(pilot[step, None].astype(float), capture[step].astype(float), rcond=None)
                    np.testing.assert_allclose(clean[step], capture[step] - expected * pilot[step], atol=1)
                    # Truncating to int16 biases the projection by under one unit.
                    self.assertLess(abs(clean[step] @ pilot[step]) / 480 / 400, 1)
                # A pilot-only tail has no speech to project, so nothing remains.
                stamped[tail:] = pilot[tail:]
                clean = self.uplink(stamped, stamped // 2, scenario="aec")[1]["clean"]
                self.assertFalse(clean[tail:].any())

    def test_downlink_partial_block_is_scored(self):
        for ms in (8090, 8010):
            with self.subTest(ms=ms), tempfile.TemporaryDirectory() as directory:
                _, _, stamped = self.tail_fixture(ms, 5)
                with patch("grader.audio.subprocess.run"), patch("grader.audio.csv.DictReader", return_value=[{"moslqo": "5"}]):
                    Path(directory, "scores.csv").touch()
                    scores, latency = score_downlink(stamped, stamped, np.arange(len(stamped)) / 48, Path(directory))
                self.assertEqual(latency, [0.0] * (ms // 10))
                self.assertEqual(scores["audio_coverage_pct"], 100)

    def test_missing_partial_block_is_not_fabricated(self):
        for ms in (6460, 7970, 6080):
            for damage in ("zero", "truncate", "noise"):
                for scenario in ("clean", "aec"):
                    with self.subTest(ms=ms, damage=damage, scenario=scenario):
                        _, _, stamped = self.tail_fixture(ms, 100)
                        tail = ms // 100 * 4800
                        capture = stamped.copy()
                        if damage == "zero":
                            capture[tail:] = 0
                        elif damage == "truncate":
                            capture = capture[:tail]
                        else:
                            capture[tail:] = np.random.default_rng(3).normal(0, 2500, len(capture) - tail)
                        corpus = dict(transcript="hello", speech_windows_ms=[[0, ms]])
                        scores, details = self.uplink(stamped, capture, corpus, scenario=scenario)
                        self.assertEqual(details["latency_ms"], [0.0] * (tail // 480) + [None] * (ms % 100 // 10))
                        for key in ("audio_coverage_pct", "speech_coverage_pct"):
                            self.assertAlmostEqual(scores[key], 100 * (ms // 100 * 10) / (ms // 10))
                        np.testing.assert_array_equal(details["clean"][tail:], capture[tail:])

    def test_missing_stub_is_untouched(self):
        speech, _, stamped = self.tail_fixture(6460, 100)
        capture = stamped.copy()
        capture[-100:] = 0
        scores, details = self.uplink(stamped, capture)
        np.testing.assert_array_equal(details["clean"], np.r_[speech[:-100], np.zeros(100)])
        self.assertEqual(scores["audio_coverage_pct"], 100)
        # A stub arriving without its preceding step has no established offset.
        capture = stamped.copy()
        capture[-580:-100] = 0
        details = self.uplink(stamped, capture)[1]
        np.testing.assert_array_equal(details["clean"][-580:], capture[-580:])

    def test_gap_inside_partial_block_recovers_shifted_steps(self):
        for ms, gap in ((190, 110), (190, 170), (6460, 6430), (6460, 6440), (6460, 6390), (6460, 6400)):
            with self.subTest(ms=ms, gap=gap):
                speech, _, stamped = self.tail_fixture(ms)
                lost = slice(gap * 48, gap * 48 + 480)
                _, details = self.uplink(stamped, np.delete(stamped, lost))
                tick = gap // 10
                self.assertEqual(details["latency_ms"], [0.0] * tick + [None] + [-10.0] * (ms // 10 - tick - 1))
                np.testing.assert_array_equal(details["clean"], np.delete(speech, lost))

    def test_partial_block_after_blackout(self):
        # The last whole block is lost, so only earlier anchors give an offset.
        for ms in (8010, 6460):
            with self.subTest(ms=ms):
                _, _, stamped = self.tail_fixture(ms)
                tail = ms // 100 * 4800
                capture = stamped.copy()
                capture[tail - 9600:tail] = 0
                latency = self.uplink(stamped, capture)[1]["latency_ms"]
                self.assertEqual(latency, [0.0] * (tail // 480 - 20) + [None] * 20 + [0.0] * (ms % 100 // 10))

    def test_bad_timestamps_fail_loud(self):
        reference = fixture(9_600)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "timestamps.json"
            path.write_text('{"origin_ms": 0, "audio": [{"sample": 1, "capture_ms": 0}]}')
            with self.assertRaises(ValueError):
                score_uplink(reference, reference, {"transcript": "hello"}, timestamps=path, hypothesis="hello")


class CorpusFixture(unittest.TestCase):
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


class VoiceCorpus(CorpusFixture):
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
        corpus = json.loads((first / "corpus.json").read_text())
        prompt = next(asset for asset in corpus["assets"] if asset["id"] == "caller-turn-01")
        prompt.update(transcript="Hello!", normalized_transcript="hello")
        provenance = dict(text_normalizer_version=TEXT_NORMALIZER_VERSION, asr_model_sha256=ASR_MODEL_SHA256)
        for key, expected in (("raw", "Hello!"), ("spoken", "hello")):
            if key == "spoken":
                del prompt["transcript"]
            (first / "corpus.json").write_text(json.dumps(corpus))
            output = self.root / "nested" / key
            with patch("grader.voice.score.transcribe", return_value={"text": "Hello", "tokens": [], "timestamps": []}):
                grade(first, capture, output)
            report = json.loads((output / "report.json").read_text())
            for field, value in provenance.items():
                self.assertEqual(report[field], value)
                self.assertNotIn(field, report["uplink"])
            self.assertEqual(json.loads((output / "transcript.json").read_text()),
                             dict(reference=expected, hypothesis="Hello", entities=["hello"], **provenance))
        self.assertTrue((output / "comparison.mp4").is_file())
        self.assertEqual({path.name for path in output.iterdir()}, {"report.json", "transcript.json", "voice-timeline.jsonl", "conversation.wav", "comparison.mp4"})

    def conversation(self, *, partial=False, timed=False, overlap_only=False):
        self.capture = self.root / "capture"
        self.capture.mkdir()
        self.stamped = self.root / "stamped"
        self.meta = dict(scenario="aec", render_tap=True, acoustic_delay_ms=20,
                         enr_db=10 * np.log10(0.25).item(), rir_asset_id="rir-small-room",
                         uplink_asset_id="caller-turn-01", downlink_asset_id="downlink-reply-01")
        prompt = next(asset for asset in self.manifest["assets"] if asset["id"] == "caller-turn-01")
        prompt.update(transcript="new bay new york york", entities=["new bay", {"text": "new york"}],
                      speech_windows_ms=[[200, 400]])
        if timed:
            prompt["word_timestamps_ms"] = [210, 240, 270, 320, 370]
        else:
            del prompt["word_timestamps_ms"]
        rng = np.random.default_rng(42)
        near = rng.choice([-1000, 1000], 600 * 48).astype(np.int16)
        near[:200 * 48] = near[400 * 48:] = 0
        render = rng.choice([-500, 500], len(near)).astype(np.int16)
        render[500 * 48:] = 0
        if partial:
            render[280 * 48:330 * 48] = 0
        if overlap_only:
            render[:180 * 48] = render[380 * 48:] = 0
        write_wav(self.files["caller-turn-01"], near)
        write_wav(self.files["downlink-reply-01"], render)
        write_wav(self.files["rir-small-room"], np.array([16384]))
        stamp_voice(self.manifest, self.files, self.stamped)
        self.mic = read_wav(self.stamped / "caller-turn-01.wav")
        self.render = read_wav(self.stamped / "downlink-reply-01.wav")
        self.echo = np.roll(render, 20 * 48)
        # The first mic sample is 50 ms before origin, with 80 ms transit.
        self.clock("timestamps.json", 1000, [(0, 950)])
        self.clock("downlink_timestamps.json", 990, [(0, 970)])
        write_wav(self.capture / "downlink.wav", np.pad(self.render, (30 * 48, 0)))
        self.asr = dict(text=prompt["transcript"], tokens=["▁new", "▁ba", "y", "▁new", "▁york", "▁york"],
                        timestamps=[0.34, 0.37, 0.38, 0.40, 0.45, 0.50])

    def clock(self, name, origin, blocks):
        rows = [dict(sample=ms * 48, capture_ms=value) for ms, value in blocks]
        (self.capture / name).write_text(json.dumps(dict(origin_ms=origin, audio=rows)))

    def run_grade(self, mic, name="result"):
        output = self.root / name
        write_wav(self.capture / "audio.wav", np.pad(mic, (130 * 48, 0)))
        (self.capture / "metadata.json").write_text(json.dumps(self.meta))
        run = subprocess.run

        def record_evidence(command, **kwargs):
            if command[0] == "ffmpeg":
                self.cues = (Path(command[-1]).parent.parent / "conversation.srt").read_text()
            return run(command, **kwargs)

        with patch("grader.voice.score.transcribe", return_value=self.asr) as oracle, patch("subprocess.run", record_evidence):
            grade(self.stamped, self.capture, output)
            oracle.assert_called_once()
        rows = [json.loads(line) for line in (output / "voice-timeline.jsonl").read_text().splitlines()]
        return json.loads((output / "report.json").read_text()), rows

    def test_stamped_aec_pass_through(self):
        self.conversation()
        report, rows = self.run_grade(self.mic + self.echo)
        aec = report["aec"]
        self.assertAlmostEqual(aec["erle_db"], 0, delta=0.1)
        self.assertEqual(aec["false_barge_in_rate_pct"], 100)
        self.assertTrue(rows[10]["aec_residual_echo"])

    def test_stamped_aec_ideal_untimed_and_timeline(self):
        self.conversation()
        write_wav(self.capture / "downlink.wav", np.pad(self.render // 4, (30 * 48, 0)))
        mic = self.mic.copy()
        mic[:200 * 48] //= 4
        report, rows = self.run_grade(mic)
        aec = report["aec"]
        self.assertGreater(aec["erle_db"], 50)
        self.assertEqual(aec["false_barge_in_rate_pct"], 0)
        self.assertEqual(aec["double_talk_wer"], 0)
        self.assertEqual(aec["speech_coverage_pct"], 100)
        self.assertEqual(report["downlink"]["ttfa_ms"], 10)
        self.assertEqual([r["sample_10ms"] for r in rows if r["aec_double_talk"]], list(range(20, 40)))
        self.assertEqual([r["sample_10ms"] for r in rows if r["aec_far_end_only"]], [*range(2, 20), *range(40, 52)])
        self.assertEqual(rows[20]["latency_ms"], 80)
        self.assertEqual(len(rows), 60)
        self.assertIn("00:00:00,200 --> 00:00:00,400", self.cues)
        self.assertIn("\ndouble-talk\n", self.cues)

    def test_stamped_aec_suppression_keeps_denominator(self):
        self.conversation()
        self.asr = dict(text="", tokens=[], timestamps=[])
        report, rows = self.run_grade(np.zeros_like(self.mic))
        self.assertEqual(report["aec"]["speech_coverage_pct"], 0)
        self.assertEqual(report["aec"]["double_talk_wer"], 1)
        self.assertEqual(report["aec"]["entity_accuracy_pct"], 0)
        self.assertTrue(rows[25]["aec_double_talk"])
        self.assertFalse(rows[25]["matched"])

    def test_stamped_aec_partial_untimed_rejected(self):
        self.conversation(partial=True)
        with self.assertRaisesRegex(ValueError, "word_timestamps_ms"):
            self.run_grade(self.mic)
        self.assertFalse((self.root / "result").exists())

    def test_stamped_aec_no_far_only_rejected(self):
        self.conversation(overlap_only=True)
        with self.assertRaisesRegex(ValueError, "far-end-only"):
            self.run_grade(self.mic)

    def test_stamped_aec_partial_timed_entity_and_asr(self):
        self.conversation(partial=True, timed=True)
        # "new york" crosses the echo gap, though both words occur elsewhere.
        self.asr["tokens"][-1] = "▁wrong"
        self.asr["tokens"].insert(0, "▁echo")
        self.asr["timestamps"].insert(0, 0.23)
        self.asr["text"] = "echo new bay new york wrong"
        self.meta.update(ip_rebind_ms=240, rebind_window_ms=20)
        mic = self.mic.copy()
        mic[:200 * 48] = 0  # ASR echo precedes the first pilot match.
        report, rows = self.run_grade(mic)
        self.assertEqual(report["uplink"]["rebind_wer"], 0)
        self.assertEqual(report["aec"]["entity_accuracy_pct"], 100)
        self.assertEqual(report["aec"]["double_talk_wer"], 0.25)
        self.assertAlmostEqual(report["aec"]["false_barge_in_rate_pct"], 100 / 30)
        self.assertEqual(rows[32]["aec_segment"], "inactive")

    def test_stamped_barge_gap_leak_bytes_and_timeline(self):
        self.conversation()
        self.meta.update(scenario="barge-in", burst_origin_ms=980, barge_in_onset_ms=1105)
        # Non-aligned onset, 120 ms to stop, 100 ms gap, 30 ms leak.
        speaker = np.r_[np.zeros(30 * 48), self.render[:225 * 48],
                        self.render[325 * 48:355 * 48], np.zeros(120 * 48)]
        write_wav(self.capture / "downlink.wav", speaker)
        self.clock("downlink_timestamps.json", 990, [(0, 970), (255, 1325)])
        wire = self.capture / "wire_bytes_series.jsonl"
        wire.write_text("".join(json.dumps(dict(timestamp_ms=t, down_bytes=b)) + "\n"
                                for t, b in [(1100, 100), (1200, 300), (1300, 700), (1500, 900)]))
        report, rows = self.run_grade(self.mic)
        down = report["downlink"]
        self.assertEqual(down["ttfa_ms"], 20)
        self.assertEqual(down["barge_in_stop_ms"], 120)
        self.assertEqual(down["barge_in_post_stop_leak_ms"], 30)
        self.assertEqual(down["post_interrupt_wire_bytes"], 290)
        self.assertEqual(down["post_interrupt_tail_wire_bytes"], 790)
        self.assertEqual(rows[10]["barge_in_onset_ms"], 105)
        self.assertEqual(rows[22]["barge_in_silence_start_ms"], 225)
        self.assertEqual(rows[25]["barge_in_phase"], "silent")
        self.assertEqual([row["sample_10ms"] for row in rows if row["barge_in_phase"] == "leak"], [32, 33, 34])
        self.assertEqual(rows[22]["barge_in_phase"], "silent")
        self.assertIn("00:00:00,105 --> 00:00:00,225", self.cues)
        self.assertIn("00:00:00,325 --> 00:00:00,355", self.cues)
        for key in ("barge_in_stop_ms", "barge_in_post_stop_leak_ms", "post_interrupt_wire_bytes", "post_interrupt_tail_wire_bytes"):
            for bad in (-1, float("nan"), float("inf")):
                with self.subTest(key=key, bad=bad), self.assertRaises(ValueError):
                    validate({**report, "downlink": {**down, key: bad}})

    def test_barge_requires_speaker_onset_and_valid_wire(self):
        self.conversation()
        self.meta["render_tap"] = False
        with self.assertRaisesRegex(ValueError, "live render tap"):
            self.run_grade(self.mic)
        self.meta.update(scenario="barge-in")
        with self.assertRaisesRegex(ValueError, "onset"):
            self.run_grade(self.mic)
        self.meta["barge_in_onset_ms"] = 1100
        wire = self.capture / "wire_bytes_series.jsonl"
        for points in ([(1000, 5), (1200, 2)], [(1200, 5)], [(1100, 1), (1090, 2)]):
            wire.write_text("".join(json.dumps(dict(timestamp_ms=t, down_bytes=b)) + "\n" for t, b in points))
            with self.assertRaisesRegex(ValueError, "wire"):
                self.run_grade(self.mic)
        (self.capture / "downlink.wav").unlink()
        with self.assertRaisesRegex(ValueError, "downlink.wav"):
            self.run_grade(self.mic)

    def test_aec_partial_mic_gap_charges_missing_speech(self):
        self.conversation(timed=True)
        # Drop caller 250..300 ms from PCM while retaining the wall-clock gap.
        self.clock("timestamps.json", 1000, [(0, 950), (380, 1380)])
        mic = np.r_[self.mic[:250 * 48], self.mic[300 * 48:]]
        self.asr["timestamps"] = [0.34, 0.37, 0.38, 0.40, 0.45]
        self.asr["tokens"].pop(3)
        self.asr["text"] = "new bay york york"
        self.meta.update(ip_rebind_ms=350, rebind_window_ms=80)
        report, rows = self.run_grade(mic)
        self.assertEqual(report["uplink"]["rebind_wer"], 0)
        self.assertEqual(report["aec"]["speech_coverage_pct"], 75)
        self.assertEqual(report["aec"]["double_talk_wer"], 0.2)
        self.assertFalse(rows[26]["matched"])
        self.assertTrue(rows[26]["aec_double_talk"])
        self.assertEqual(rows[30]["latency_ms"], 80)

    def test_barge_short_trailing_silence_is_not_a_stop(self):
        self.conversation()
        self.meta.update(scenario="barge-in", barge_in_onset_ms=1100)
        write_wav(self.capture / "downlink.wav", np.r_[self.render[:200 * 48], np.zeros(99 * 48)])
        report, _ = self.run_grade(self.mic)
        self.assertIsNone(report["downlink"]["barge_in_stop_ms"])
        self.assertIsNone(report["downlink"]["barge_in_post_stop_leak_ms"])


class VoiceCalibration(CorpusFixture):
    """Check the calibration runner on synthetic media with a fake recognizer."""

    SECRET = "zebra quartz"

    def setUp(self):
        super().setUp()
        by_digest = {digest: self.files[name] for name, _, digest in VOICE_ASSETS}
        for asset in self.manifest["assets"]:
            if asset["role"] in ("caller_prompt", "downlink_reply"):
                asset.update(transcript=self.SECRET, entities=self.SECRET.split())
                write_wav(self.files[asset["id"]], np.random.default_rng(5).normal(0, 2500, 160 * 48))
        self.enter(patch.object(calibrate, "fetch", lambda _, asset: by_digest[asset[1]]))
        self.enter(patch.object(calibrate, "stamp_voice_from_cache", lambda _, output: stamp_voice(self.manifest, self.files, output)))

    def enter(self, patcher):
        self.addCleanup(patcher.stop)
        return patcher.start()

    def compare(self, hear, codec=lambda samples, _: samples):
        """Run the comparison in-process; hear(run) is what the run-th recognizer transcribes."""
        self.sherpa, self.commands, runs = MagicMock(), [], []

        def build(**_):
            runs.append(None)
            recognizer = MagicMock()
            recognizer.create_stream.return_value.result.text = hear(len(runs))
            return recognizer

        self.sherpa.OfflineRecognizer.from_transducer.side_effect = build

        def spawn(command):
            self.commands.append(command)
            directory, precision, clips, output = command
            self.visible = {path.name: np.load(path) for path in clips.iterdir()}
            calibrate.recognize(directory, precision, clips, output)

        work = self.root / "work"
        work.mkdir()
        self.enter(patch.dict("sys.modules", sherpa_onnx=self.sherpa))
        self.enter(patch.object(calibrate, "unpack", lambda item, _: Path("/models") / item.name))
        self.enter(patch.object(calibrate, "_spawn", spawn))
        self.enter(patch.object(calibrate, "RECOGNIZER_JOBS", 1))
        self.enter(patch.object(calibrate, "opus", codec))
        return calibrate.compare_checkpoints(self.root, work)

    def test_recognizer_never_sees_references(self):
        report = self.compare(lambda _: "something else")
        self.assertEqual(report["failures"], [])
        clips = 4 * 5 + len(calibrate.CORRUPTIONS)
        self.assertEqual(sorted(self.visible), [f"{i:03}.npy" for i in range(clips)])
        self.assertTrue(all(clip.dtype == np.float32 for clip in self.visible.values()))
        # Clean clips are the stamped callers with the pilot cancelled exactly.
        for i in range(4):
            np.testing.assert_array_equal(self.visible[f"{i + 4:03}.npy"], self.visible[f"{i:03}.npy"])
        seen = repr((self.commands, self.sherpa.mock_calls)).casefold()
        for leak in ("hotword", "caller", *self.SECRET.split()):
            self.assertNotIn(leak, seen)

        # The calibrated recognizer is configured exactly like production scoring.
        settings = self.sherpa.OfflineRecognizer.from_transducer.call_args_list[0].kwargs
        self.sherpa.reset_mock()
        with patch.object(model, "model_dir", return_value=Path("/models/sherpa-onnx-nemo-parakeet-tdt-0.6b-v2-int8")):
            model.transcribe(np.zeros(10))
        self.assertEqual(settings, self.sherpa.OfflineRecognizer.from_transducer.call_args.kwargs)

    def test_comparison_report_schema(self):
        report = self.compare(lambda _: "Zebra quartz, said Fan.", codec=calibrate.opus)
        self.assertEqual(set(report), {"audio_s", "concurrent_recognizers", "checkpoints", "failures"})
        self.assertEqual(set(report["checkpoints"]), {"v2-int8", "v3-int8", "v2-fp16"})
        for item in report["checkpoints"].values():
            self.assertTrue(item["deterministic"])
            self.assertEqual({(row["condition"], row["caller"]) for row in item["results"]},
                             {(condition, caller) for condition in ("raw", "clean", "opus-32", "opus-48", "opus-64") for caller in calibrate.CALLERS})
            self.assertEqual({row["name_heard"] for row in item["results"] if row["caller"] == "caller-turn-02"}, {"Fan"})
            self.assertEqual({row["wer"] for row in item["results"]}, {1.0})
            self.assertGreater(item["peak_rss_mib"], 0)
        self.assertIn("| v3-int8 | opus-48 | 100.00% / 100.00% |", calibrate.comparison_table(report))

    def test_comparison_reports_unstable_and_gullible_recognizers(self):
        report = self.compare(lambda run: f"van nineteen thirty {run}")
        self.assertEqual(len(report["failures"]), 3 * (1 + len(calibrate.CORRUPTIONS)))
        self.assertIn("v2-int8: repeat run changed a transcript", report["failures"])
        self.assertIn("v2-fp16: accepted name: Van -> Percy", report["failures"])

    def test_corruption_replaces_only_its_span(self):
        samples = np.arange(480, dtype=np.int16)
        swap = calibrate.corrupt(samples, calibrate.Corruption("", (2, 4), (6, 9), ""))
        np.testing.assert_array_equal(swap, np.r_[samples[:96], samples[288:432], samples[192:]])
        blank = calibrate.corrupt(samples, calibrate.Corruption("", (2, 4), None, ""))
        np.testing.assert_array_equal(blank, np.r_[samples[:96], np.zeros(96), samples[192:]])

    def test_neutral_codec_commands(self):
        encode, decode = calibrate.opus_commands("in.wav", "x.opus", "out.wav", 48)
        self.assertEqual(encode, "ffmpeg -v error -i in.wav -c:a libopus -b:a 48k x.opus".split())
        self.assertEqual(decode, "ffmpeg -v error -i x.opus out.wav".split())

    def test_pilot_checks_catch_residue_and_fabricated_tails(self):
        stamp_voice(self.manifest, self.files, self.root / "ref")
        names = calibrate.CALLERS + calibrate.REPLIES
        raw = {name: read_wav(self.files[name]) for name in names}
        stamped = {name: read_wav(self.root / f"ref/{name}.wav") for name in names}
        assets = {asset["id"]: asset for asset in self.manifest["assets"]}
        rows, failures = calibrate.pilot_checks(raw, stamped, assets)
        self.assertEqual(failures, [])
        self.assertEqual({(row["tail_ms"], row["zeroed_tail_coverage_pct"], row["truncated_tail_coverage_pct"]) for row in rows}, {(60, 62.5, 62.5)})
        residue = dict(raw, **{"caller-turn-01": np.r_[raw["caller-turn-01"][:-1], 9999]})
        rows, failures = calibrate.pilot_checks(residue, stamped, assets)
        self.assertEqual((rows[0]["mismatched_samples"], rows[0]["mismatched_tail_samples"], len(failures)), (1, 1, 1))
        # A scorer that credits audio it never received must be caught.
        with patch.object(calibrate, "score_uplink", lambda reference, _, asset, **options: score_uplink(reference, reference, asset, **options)):
            self.assertEqual(len(calibrate.pilot_checks(raw, stamped, assets)[1]), 2 * len(names))

    def test_verification_detects_failures(self):
        section = dict(speech_coverage_pct=100, audio_coverage_pct=100, silence_pct=0, underruns=0)
        good = dict(uplink=dict(section, wer=0, entity_accuracy_pct=100, intelligible_turn_pct=100), downlink=dict(section, visqol_mos=4.7))
        self.assertEqual(calibrate.floor_failures(good), [])
        for side, key, bad in (("uplink", "wer", 0.21), ("uplink", "entity_accuracy_pct", 99), ("uplink", "intelligible_turn_pct", 0),
                               ("downlink", "visqol_mos", None), ("downlink", "visqol_mos", 2.7), ("uplink", "speech_coverage_pct", 97),
                               ("downlink", "audio_coverage_pct", 97), ("downlink", "silence_pct", 0.1), ("uplink", "underruns", 1)):
            with self.subTest(side=side, key=key, bad=bad):
                self.assertEqual(len(calibrate.floor_failures({**good, side: {**good[side], key: bad}})), 1)

        expected = {"uplink.wer": "up", "uplink.speech_coverage_pct": "down"}
        worse = dict(uplink=dict(good["uplink"], wer=0.5, speech_coverage_pct=60))
        self.assertEqual(calibrate.degradation_failures("loss", good, worse, expected), [])
        hidden = dict(uplink=dict(worse["uplink"], speech_coverage_pct=100))
        self.assertEqual(calibrate.degradation_failures("loss", good, hidden, expected),
                         ["loss: uplink.speech_coverage_pct went 100 -> 100, expected down"])

        first, second = self.root / "a", self.root / "b"
        for directory in (first, second):
            directory.mkdir()
            for name in calibrate.EVIDENCE:
                (directory / name).write_text("same")
        self.assertEqual(calibrate.evidence_differences(first, second), [])
        (second / "comparison.mp4").write_text("diff")
        self.assertEqual(calibrate.evidence_differences(first, second), ["comparison.mp4"])


if __name__ == "__main__":
    unittest.main()
