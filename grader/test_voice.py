"""Offline deterministic tests for the voice epoch-1 contract and corpus fixture."""

import itertools
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
import wave
from concurrent.futures import ProcessPoolExecutor
from contextlib import contextmanager
from itertools import product, repeat
from pathlib import Path
from unittest.mock import Mock, patch

import numpy as np

from . import audio, perceptual
from .audio import STEP, VOICE_PILOT, pilot, read_wav, visqol, write_wav
from .stamp import VOICE_ASSETS, VOICE_MANIFEST, fetch, stamp_voice, validate_voice_manifest
from .voice import align, calibrate, clock as voice_clock, model, registry, score
from .voice.full_band import locate as full_band_locate
from .voice.report import EPOCH, EVIDENCE, SCHEMA_VERSION, SUPPORTED_SCHEMA_VERSIONS, validate
from .voice.model import ASR_MODEL_SHA256
from .voice.recovery import graded_outages
from .voice import normalize as normalizer
from .voice.normalize import TEXT_NORMALIZER_VERSION, normalize, normalize_aligned
from .voice.rir import convolve_rir, derive_masks, score_aec, synthesize_echo
from .voice.score import _active_steps, _activity, _barge_in_metrics, _check_capture_span, _double_talk_text, _entity_accuracy, _interruptions, _project_caller_grid, _rebind_scores, _transcript_words, _word_times, grade, score_downlink, to_caller_ms, word_error_rate
from .voice.clock import _alignment, _clock, agent_clock, manifests, playout_floor


def offline():
    patches = (patch.object(perceptual, "score_dnsmos", return_value=dict.fromkeys(perceptual.DNSMOS)),
               patch.object(perceptual, "score_aecmos", return_value=dict(aecmos_echo=3.5, aecmos_deg=4.1)))
    for item in patches:
        item.start()
    return patches


def workers():
    return ProcessPoolExecutor(min(4, os.cpu_count() or 1), initializer=offline)


def setUpModule():
    global POOL
    for item in offline():
        unittest.addModuleCleanup(item.stop)
    POOL = unittest.enterModuleContext(workers())


def score_uplink(reference, capture, asset, *, timestamps=None, **options):
    """Synthetic captures play on a uniform clock unless the test records its own."""
    if timestamps is None:
        timestamps = dict(origin_ms=0, audio=[dict(sample=0, capture_ms=0)] if len(capture) else [])
    return score.score_uplink(reference, capture, {**VOICE_PILOT, **asset}, timestamps=timestamps, **options)


@contextmanager
def voice_epoch(number):
    """Grade an uplink the way another epoch does."""
    with patch.object(voice_clock, "EPOCH", number), patch.object(score, "EPOCH", number):
        yield


def played_out(arrivals, floor=0, length=20):
    """Queue chunks one at a time, as Pion's `playout.go` does. The harness has to agree with it."""
    starts, end = [], -math.inf
    for at in arrivals:
        starts.append(max(at, end) if starts else max(min(arrivals) + floor, at))
        end = starts[-1] + length
    return starts


def fixture(length=96_000):
    speech = np.random.default_rng(7).normal(0, 2500, length).astype("<i2")
    pilot = np.random.default_rng(1).choice([-400, 400], (length + 7) // 8).repeat(8)[:length]
    return (speech + pilot).astype("<i2")


def uplink(stamped, capture, corpus=None, metadata=None):
    return score_uplink(stamped, capture, corpus or {"transcript": "hello"}, metadata=metadata or {},
                        hypothesis=dict(text="hello", tokens=["▁hello"], timestamps=[0]))


def coverage(stamped, speech, steps, capture, locate=None):
    """Return the percentage of active steps a capture earns, and its matches."""
    clock = np.arange(len(capture)) / 48
    matches = locate(stamped, capture, clock) if locate else align.locate(stamped, speech, capture, clock)
    heard = np.zeros(len(steps), dtype=bool)
    heard[[sample // STEP for sample in matches]] = True
    return 100 * heard[steps].mean(), matches


def waiting(stamped, speech, steps, capture, waits):
    """Match a capture whose clock waits by {sample: ms}. Return the lost steps and each step's latency."""
    clock = np.arange(len(capture)) / 48
    for sample, ms in waits.items():
        clock[sample:] += ms
    matches = align.locate(stamped, speech, capture, clock)
    lost = {step for step in np.flatnonzero(steps) if step * STEP not in matches}
    return lost, {sample // STEP: clock[position] - sample / 48 for sample, position in matches.items()}


def downlink_mos(stamped, capture):
    with tempfile.TemporaryDirectory() as directory:
        return score_downlink(stamped, capture, np.arange(len(capture)) / 48, Path(directory), corpus=VOICE_PILOT, burst_origin_ms=0)[0]["visqol_mos"]


def waiting_case(args):
    """Match a capture whose clock waits by {sample: ms}."""
    stamped, speech, steps, waits = args
    clock = np.arange(len(stamped)) / 48
    for sample, ms in waits.items():
        clock[sample:] += ms
    matches = align.locate(stamped, speech, stamped, clock)
    lost = {step for step in np.flatnonzero(steps) if step * STEP not in matches}
    return lost, {sample // STEP: clock[position] - sample / 48 for sample, position in matches.items()}


class Registry(unittest.TestCase):
    """One list of metrics and epochs, and one epoch per process."""

    # Numbers that no real epoch or schema has yet.
    staged = registry.Epoch(max(registry.EPOCHS) + 1, *[max(epoch.schema_version for epoch in registry.EPOCHS.values()) + 1] * 2,
                            f"profiles/voice-epoch-{max(registry.EPOCHS) + 1}/policy.toml")

    def checkout(self):
        """Copy the grader into a checkout with a staged epoch of its own, whose policy asks for more."""
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        for name in ("grader", "profiles"):
            shutil.copytree(registry.ROOT / name, root / name, ignore=shutil.ignore_patterns("__pycache__"))
        folder = root / f"profiles/voice-epoch-{self.staged.number}"
        policy = (root / registry.EPOCHS[registry.ACTIVE].policy).read_text()
        for name, value in (("epoch", self.staged.number), ("schema_version", self.staged.schema_version), ("min_visqol_mos", 4.9)):
            policy, count = re.subn(rf"(?m)^{name} = .*$", f"{name} = {value}", policy)
            self.assertEqual(count, 1)
        folder.mkdir()
        (folder / "policy.toml").write_text(policy)
        epochs = {**registry.EPOCHS, self.staged.number: self.staged}
        (root / "profiles/voice/epochs.toml").write_text(f"active = {registry.ACTIVE}\nstaged = {self.staged.number}\n" + "".join(
            f'[epochs.{number}]\nfirst_schema = {epoch.first_schema}\nschema_version = {epoch.schema_version}\npolicy = "{epoch.policy}"\n'
            for number, epoch in epochs.items()))
        return root

    def test_calibrate_loads_the_selected_epoch(self):
        root = self.checkout()
        environment = {name: value for name, value in os.environ.items() if name != registry.VARIABLE} | dict(PYTHONPATH=str(root))
        # Stand in for the corpus run, and ask a process like the real graders which epoch it stamps.
        code = """if True:
            import subprocess, sys
            from grader.voice import calibrate
            def verify(*_):
                child = "from grader.voice import score; print(score.EPOCH, score.SCHEMA_VERSION)"
                print(calibrate.POLICY["epoch"], calibrate.POLICY["min_visqol_mos"], flush=True)
                sys.exit(subprocess.run([sys.executable, "-c", child]).returncode)
            calibrate.verify = verify
            calibrate.main()"""

        def ask(*options):
            return subprocess.run([sys.executable, "-c", code, "--verify", *options], cwd=root, env=environment, text=True, capture_output=True)

        active, staged = registry.EPOCHS[registry.ACTIVE], self.staged
        now = f"{active.number} {registry.policy(active)['min_visqol_mos']} {active.number} {active.schema_version}"
        then = f"{staged.number} 4.9 {staged.number} {staged.schema_version}"
        for options, wanted in (((), now), (("--epoch", str(active.number)), now), (("--epoch", str(staged.number)), then), ((f"--epoch={staged.number}",), then)):
            with self.subTest(options=options):
                result = ask(*options)
                self.assertEqual((result.stdout.split(), result.returncode), (wanted.split(), 0), result.stderr)
        # A retired epoch's runs can be read, but this code no longer measures it.
        refused = ask("--epoch", "2")
        self.assertEqual(refused.returncode, 2)
        self.assertIn("invalid choice", refused.stderr)
        # The launcher restarts too, not only `python3 -c`.
        shown = subprocess.run([root / "grader/voice-calibrate", "--epoch", str(staged.number), "--help"], cwd=root, env=environment, text=True, capture_output=True, check=True)
        self.assertIn(f"(default: {staged.number})", " ".join(shown.stdout.split()))
        environment[registry.VARIABLE] = "2"
        self.assertIn("not an active or staged Voice epoch", ask().stderr)

    def test_every_epoch_names_its_own_policy(self):
        for epoch in registry.EPOCHS.values():
            self.assertEqual(registry.policy(epoch)["epoch"], epoch.number)
        with self.assertRaisesRegex(ValueError, "is not epoch 3"):
            registry.policy(registry.EPOCHS[3]._replace(policy=registry.EPOCHS[2].policy))

    def test_replies_drop_at_the_start_and_the_middle_for_each_length(self):
        for number in range(4, max(registry.EPOCHS) + 1):
            replies = {name: (scenario["blackout_ms"], scenario["placement"], scenario["after_ttfa_ms"])
                       for name, scenario in registry.policy(registry.EPOCHS[number])["scenarios"].items() if scenario["kind"] == "downlink-blackout"}
            self.assertEqual(replies, {f"tts-blackout-{length}-{place}": (length, place, at)
                                       for length in (500, 1500) for place, at in (("start", 0), ("mid", 500))}, number)

    def test_both_directions_lose_the_same_lengths(self):
        # Epochs 1 to 3 dropped the caller for 0.5 and 1.5 s, and the reply for 0.5 and 2 s.
        for number in range(4, max(registry.EPOCHS) + 1):
            lengths = {"up": set(), "down": set()}
            for scenario in registry.policy(registry.EPOCHS[number])["scenarios"].values():
                if "blackout_ms" in scenario:
                    lengths[scenario["direction"]].add(scenario["blackout_ms"])
            self.assertEqual(lengths["up"], lengths["down"], number)


    def test_refuses_a_registry_that_consumers_would_misread(self):
        metric = dict(label="New", about="New.", unit="ms", better="lower", table="caller", type="number")
        epoch = dict(first_schema=1, schema_version=1, policy="policy.toml")

        def schema(**change):
            return registry._schema(dict(tables=[dict(id="caller", label="Caller")], fields={}, observed={}, metrics={"uplink.new": metric | change}))

        schema()
        for bad in (dict(tabel="caller"), dict(table="other"), dict(better="best"), {"with": ["uplink.other"]}, dict(type="float"), dict(derived=True)):
            with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, "uplink.new"):
                schema(**bad)
        for bad in (dict(active=2), dict(active=1, staged=1), dict(active=1, stage=2)):
            with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, "epoch"):
                registry._epochs(dict(epochs={"1": epoch}, **bad))
        for published in (False, "false"):
            with self.subTest(published=published), self.assertRaisesRegex(ValueError, "unpublished"):
                registry._epochs(dict(epochs={"1": dict(epoch, published=published)}, active=1))

    def test_refuses_a_score_shown_without_its_pair(self):
        metric = dict(label="New", about="New.", unit="ms", better="lower", table="caller", type="number")

        def schema(score, pair):
            metrics = {"uplink.score": metric | {"with": ["uplink.pair"]} | score, "uplink.pair": metric | pair}
            return registry._schema(dict(tables=[dict(id="caller", label="Caller")], fields={}, observed={}, metrics=metrics))

        charted = dict(column=dict(label="New", chart="caller"))
        for score, pair in (({}, {}), (charted, charted), (dict(quick=dict(label="new")),) * 2, (dict(kinds=["aec"]), {}), ({"not": ["aec"]},) * 2):
            schema(score, pair)
        for score, pair in ((dict(quick=dict(label="new")), {}), (dict(column=dict(label="New")), {}), (charted, dict(column=dict(label="New"))),
                            ({}, dict(kinds=["aec"])), ({}, {"not": ["aec"]}), (dict(kinds=["aec"]), {"not": ["aec"]})):
            with self.subTest(score=score, pair=pair), self.assertRaisesRegex(ValueError, "uplink.score .* pair uplink.pair"):
                schema(score, pair)

    def test_pairs_hold_in_every_chart_and_at_every_schema(self):
        metric = dict(label="New", about="New.", unit="ms", better="lower", table="caller", type="number")

        def schema(score, pair, **change):
            metrics = {"uplink.score": metric | {"with": ["uplink.pair"]} | score, "uplink.pair": metric | pair}
            return registry._schema(dict(tables=[dict(id="caller", label="Caller")], fields={}, observed={}, metrics=metrics) | change)

        def column(chart, since=1):
            return dict(column=dict(label="New", chart=chart, since_schema=since))

        # A pair's own column may come later than its metric, but not later than the score that needs it.
        for score, pair in ((column("a"), column(["a", "b"])), (column(["a", "b"], 5), column(["b", "a"], 5)), (column("a", 5), column("a")),
                            (column("a") | dict(since_schema=5), column("a", 5)), (column("a"), column("a") | dict(since_schema=5))):
            with self.subTest(score=score, pair=pair):
                schema(score, pair)
        for score, pair in ((column(["a", "b"]), column("a")), (column("a"), column("a", 5)), (column("a"), column("a", 6) | dict(since_schema=5)),
                            (dict(quick=dict(label="new")), dict(quick=dict(label="new", since_schema=5)))):
            with self.subTest(score=score, pair=pair), self.assertRaisesRegex(ValueError, "uplink.score .* pair uplink.pair"):
                schema(score, pair)
        with self.assertRaisesRegex(ValueError, "typo"):
            schema(column("a"), column("a"), charts=dict(typo=5))

    def test_added_delay_leaves_earlier_schemas_alone(self):
        self.assertEqual([column.get("chart") for column in registry.columns(20) if column["key"].startswith("downlink.")],
                         ["answer", "answer", "answer", None, None])
        names = {name for name, _ in registry.quick(21)} - {name for name, _ in registry.quick(20)}
        self.assertEqual(names, {"added delay (ms)", "reply audio", "reply gaps"})
        for chart in ("reply-start", "reply-mid"):
            shown = {column["key"] for column in registry.columns(21) if chart in column.get("chart", [])}
            self.assertLessEqual({"downlink.added_delay_ms", *registry.METRICS["downlink.added_delay_ms"]["with"]}, shown)

    def test_epoch_locked_aec_parameters(self):
        self.assertEqual(registry.EPOCHS[3].schema_version, 20)
        for number, lead, enr in ((3, 1000, 0), (4, 1500, -6)):
            with self.subTest(epoch=number):
                aec = registry.policy(registry.EPOCHS[number])["scenarios"]["aec"]
                self.assertEqual((aec["far_lead_ms"], aec["enr_db"]), (lead, enr))

    def test_added_delay_is_null_only_with_ttfa(self):
        down = dict(speech_coverage_pct=100, audio_coverage_pct=100, silence_pct=0, underruns=0)
        report = dict(schema_version=21, epoch=4, scenario="tts-blackout-500-mid")
        meters = dict.fromkeys(perceptual.DNSMOS)
        up = dict(down, **meters, trailing_lost_ms=0, end_of_turn_ms=20, speech_arrived_ms=20)
        with patch.object(registry, "validate"):
            for added, first, good in ((0, 90, True), (None, None, True), (None, 90, False), (0, None, False)):
                with self.subTest(added=added, first=first), self.assertRaisesRegex(ValueError, "normalizer" if good else "added_delay_ms does not match"):
                    validate(dict(report, suite="voice", uplink=up, downlink=dict(down, **meters, added_delay_ms=added, ttfa_ms=first)))
        kinds = registry._kinds(4)
        self.assertFalse(registry.applies(registry.METRICS["downlink.added_delay_ms"], kinds["aec"]))
        for bad, message in ((dict(ttfa_ms=1), "missing voice metric"), (dict(added_delay_ms=-1), "invalid voice metric")):
            section = {key: 0 for key, entry in registry.METRICS.items() if key.startswith("downlink.") and entry.get("required")}
            section = {key.partition(".")[2]: value for key, value in section.items() if key != "downlink.added_delay_ms"} | bad
            with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, f"{message} downlink.added_delay_ms"):
                registry.validate(dict(report, downlink=section), 21)

    def test_values_are_checked_against_their_type_and_bounds(self):
        section = dict(speech_coverage_pct=100, audio_coverage_pct=100, silence_pct=0, underruns=0)
        report = dict(suite="voice", epoch=1, schema_version=3, uplink=section)
        validate(dict(report, uplink={**section, "wer": 1.5, "post_interrupt_wire_bytes": None}, downlink={**section, "latency_ms": None, "barge_in_stop_ms": 80}))
        for side, bad in (("uplink", dict(wer=-0.1)), ("uplink", dict(wer=True)), ("uplink", dict(wer=None)), ("uplink", dict(entity_accuracy_pct=101)),
                          ("uplink", dict(underruns=1.5)), ("downlink", dict(silence_pct=math.nan)), ("downlink", dict(latency_ms=dict(p50="1"))),
                          ("downlink", dict(barge_in_stop_ms=-1)), ("downlink", dict(post_interrupt_tail_wire_bytes=math.inf))):
            with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, f"voice metric {side}.{next(iter(bad))}"):
                validate({**report, side: {**section, **bad}})
        # Schema 1 came before the barge-in scorer.
        validate(dict(report, schema_version=1, downlink={**section, "barge_in_stop_ms": -1}))

    def test_max_latency_scenarios_keep_their_base_kind(self):
        kinds = registry._kinds(registry.ACTIVE)
        self.assertEqual(kinds["blackout-500-mid-max-150"], "uplink-blackout")
        self.assertEqual(kinds["clean-max-3000"], "clean")

    def test_non_mapping_sections_are_rejected(self):
        section = dict(speech_coverage_pct=100, audio_coverage_pct=100, silence_pct=0, underruns=0)
        report = dict(suite="voice", epoch=1, schema_version=3, uplink=section)
        with self.assertRaisesRegex(ValueError, "invalid voice metric downlink"):
            validate({**report, "downlink": 7})
        with self.assertRaisesRegex(ValueError, "invalid voice metric downlink.latency_ms"):
            validate({**report, "downlink": {"latency_ms": 7}})

class VoiceGolden(unittest.TestCase):
    def test_caller_and_reply_meters_ignore_recording_slack(self):
        stamped = fixture(48000 + 123)
        speech = stamped - pilot(len(stamped), VOICE_PILOT)
        with tempfile.TemporaryDirectory() as temp, patch.object(audio, "visqol", return_value=None):
            for capture in (stamped, np.pad(stamped, (4800, 18 * 48000))):
                clock = np.arange(len(capture)) / 48
                with patch.object(perceptual, "score_dnsmos", return_value={}) as dns:
                    score_uplink(stamped, capture, {"transcript": "hi"}, hypothesis="hi")
                    for scenario in ("clean", "aec"):
                        score_downlink(stamped, capture, clock, Path(temp), scenario=scenario, corpus=VOICE_PILOT, burst_origin_ms=0)
                self.assertEqual(dns.call_count, 3)
                for call in dns.call_args_list:
                    np.testing.assert_array_equal(call.args[0], speech)

    def test_playout_ignores_jitter_but_preserves_stalls(self):
        samples = np.rint(6000 * np.cos(2 * np.pi * 400 * np.arange(48000) / 48000)).astype(np.int16)
        stamped = (samples + pilot(len(samples), VOICE_PILOT)).astype(np.int16)
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "timestamps.json"
            for wait in (0.3, 1.5, 2, 2.5, 20):
                blocks = [dict(sample=i * 960, capture_ms=i * (20 + wait)) for i in range(50)]
                path.write_text(json.dumps(dict(origin_ms=0, audio=blocks)))
                with patch.object(perceptual, "score_dnsmos", return_value={}) as dns:
                    scores, details = score_uplink(stamped, stamped, {"transcript": "hi"}, timestamps=path, hypothesis="hi")
                clean = details["clean"]
                np.testing.assert_array_equal(clean, samples)
                playout = dns.call_args.args[0]
                if wait < audio.MAX_WAIT_MS:
                    np.testing.assert_array_equal(playout, samples)
                    self.assertEqual(scores["clicks"], 0)
                else:
                    gap = np.zeros(int(48 * wait), dtype=np.int16)
                    expected = np.concatenate([np.r_[packet, gap] for packet in samples.reshape(-1, 960)])
                    np.testing.assert_array_equal(playout, expected[:-len(gap)])
                    # In the upstream detector the edges of an exact 2 ms gap
                    # in this tone still fall inside each other's RMS windows.
                    self.assertEqual(scores["clicks"], 0 if wait == 2 else 2 * 49)
                self.assertEqual(scores["true_peak_dbtp"], perceptual.true_peak(stamped))

    def test_spoken_normalization_context_and_negatives(self):
        self.assertEqual(normalize("August 15, 1882"), normalize("August fifteenth eighteen eighty two"))
        abbreviations = (("Jan", "January"), ("Feb.", "February"), ("Mar", "March"), ("Apr.", "April"),
                         ("May", "May"), ("Jun", "June"), ("Jul.", "July"), ("Aug", "August"),
                         ("Sep.", "September"), ("Oct", "October"), ("Nov.", "November"), ("Dec", "December"))
        for version, (abbreviation, full) in itertools.product((1, 2), abbreviations):
            with self.subTest(version=version, abbreviation=abbreviation), patch.object(normalizer, "TEXT_NORMALIZER_VERSION", version):
                if version >= 2 or abbreviation.casefold() == "may":
                    expected = normalize(f"{full} 14")
                else:
                    expected = [abbreviation.casefold().rstrip("."), "fourteen"]
                self.assertEqual(normalize(f"{abbreviation} 14"), expected)
                self.assertEqual(normalize("may be a modal verb"), ["may", "be", "a", "modal", "verb"])
                self.assertEqual(normalize("Mar is a name"), ["mar", "is", "a", "name"])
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
        with tempfile.TemporaryDirectory() as temp:
            down, _ = score_downlink(reference, reference, np.arange(len(reference)) / 48, Path(temp),
                                     corpus=VOICE_PILOT, burst_origin_ms=0)
        report = {"schema_version": SCHEMA_VERSION, "suite": "voice", "epoch": EPOCH, "uplink": result, "downlink": down}
        self.assertNotIn("text_normalizer_version", result)
        self.assertNotIn("asr_model_sha256", result)
        report.update(text_normalizer_version=TEXT_NORMALIZER_VERSION, asr_model_sha256=ASR_MODEL_SHA256,
                      corpus_manifest_sha256=VOICE_MANIFEST[1], dnsmos_model_sha256=perceptual.DNSMOS_MODEL[1])
        validate(report)
        with self.assertRaisesRegex(ValueError, "dnsmos_model_sha256"):
            validate(dict(report, dnsmos_model_sha256="0" * 64))
        for key in perceptual.METRICS:
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, key):
                validate(dict(report, uplink={k: v for k, v in result.items() if k != key}))

    def test_turn_ending_counts_only_unreceived_speech(self):
        reference = fixture()
        corpus = {"transcript": "hello", "speech_windows_ms": [[0, 1000], [1500, 1700]]}
        # A matched pause after the turn cannot stand in for its ending.
        for end, lost, late in ((1700, 0, 60), (1510, 190, 60), (1000, 200, None), (900, 300, None), (0, 1200, None)):
            with self.subTest(end=end):
                capture = reference.copy()
                capture[end * 48:1700 * 48] = 0
                scores, _ = score_uplink(reference, np.pad(capture, (60 * 48, 0)), corpus, hypothesis="hello")
                self.assertEqual(scores["trailing_lost_ms"], lost)
                self.assertEqual(scores["end_of_turn_ms"], late)
        scores, _ = score_uplink(reference, [], dict(corpus, speech_windows_ms=[[0, 100]]), hypothesis="")
        self.assertEqual(scores["trailing_lost_ms"], 100)
        self.assertIsNone(scores["end_of_turn_ms"])

    @voice_epoch(3)
    def test_epoch_three_arrival_includes_the_intra_chunk_discount(self):
        """The same capture, handed over on time, in one late burst, out of order, and with its ending late or lost."""
        reference = fixture()[: 96 * 960]
        corpus = {"transcript": "hello", "speech_windows_ms": [[0, 1900]]}
        chunks = len(reference) // 960
        sent = [20 * (i + 1) for i in range(chunks)]
        cases = {
            "on time": [at + 30 for at in sent],
            # Nothing gets through for a second, then all of it does at once.
            "burst": [at + 30 if at < 500 else max(at + 30, 1530) for at in sent],
            # The third to last chunk is late, so the two after it wait for it.
            "swapped": [at + 30 + (40 if i == chunks - 3 else 0) for i, at in enumerate(sent)],
            "late ending": [at + 30 if at < 1000 else max(at + 30, 3000) for at in sent],
        }
        found = {}
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "timestamps.json"
            for name, arrivals in cases.items():
                blocks, end = [], -math.inf
                for i, at in enumerate(arrivals):
                    if at > end:
                        end = at
                        blocks.append(dict(sample=960 * i, capture_ms=1000 + at))
                    end += 20
                log = dict(origin_ms=1000, audio=blocks, received=[dict(sample=960 * i, received_ms=1000 + at) for i, at in enumerate(arrivals)])
                path.write_text(json.dumps(log))
                scores, details = score_uplink(reference, reference, corpus, hypothesis="hello", timestamps=path)
                found[name] = scores["speech_arrived_ms"], scores["end_of_turn_ms"]
                # An agent that logs nothing more was handed speech only as it played.
                path.write_text(json.dumps({key: log[key] for key in ("origin_ms", "audio")}))
                live, _ = score_uplink(reference, reference, corpus, hypothesis="hello", timestamps=path)
                self.assertEqual(live["speech_arrived_ms"], live["end_of_turn_ms"])
                self.assertEqual({**live, "speech_arrived_ms": None}, {**scores, "speech_arrived_ms": None})
            for bad in ([], [dict(sample=1, received_ms=1050)], [dict(sample=0, received_ms=1051)], [dict(sample=0, received_ms=None)],
                        [dict(sample=0, received_ms=1000), dict(sample=0, received_ms=1000)], [dict(sample=0, received_ms=1000), dict(sample=len(reference), received_ms=1000)]):
                path.write_text(json.dumps(dict(origin_ms=1000, audio=[dict(sample=0, capture_ms=1050)], received=bad)))
                with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, "receipts|before it was received"):
                    score_uplink(reference, reference, corpus, hypothesis="hello", timestamps=path)
        # The last speech starts at 1890 ms, halfway into a chunk that arrives whole.
        for name, wanted in {"on time": (40, 50), "burst": (40, 1050), "swapped": (60, 90), "late ending": (1110, 2020)}.items():
            with self.subTest(name=name):
                self.assertAlmostEqual(found[name][0], wanted[0], delta=0.1)
                self.assertAlmostEqual(found[name][1], wanted[1], delta=0.1)

    def test_the_harness_plays_receipts_like_a_real_queue(self):
        random = np.random.default_rng(11)
        with tempfile.TemporaryDirectory() as folder, voice_epoch(4):
            path = Path(folder) / "timestamps.json"
            for case in range(200):
                count, floor = int(random.integers(1, 40)), int(random.choice([0, 60, 200]))
                # Jitter reorders neighbours, and a stall releases a burst.
                arrivals = 20.0 * np.arange(count) + random.exponential(15, count)
                stall = random.uniform(0, 20 * count)
                arrivals[(arrivals > stall) & (arrivals < stall + 300)] = stall + 300
                path.write_text(json.dumps(dict(origin_ms=5000, received=[dict(sample=960 * i, received_ms=5000 + at) for i, at in enumerate(arrivals)])))
                found = agent_clock(path, 960 * count, floor)
                with self.subTest(case=case):
                    np.testing.assert_allclose(found.heard[::960], played_out(arrivals, floor), atol=1e-6)
                    np.testing.assert_allclose(found.received[::960], np.maximum.accumulate(arrivals), atol=1e-6)
                    self.assertTrue((np.diff(found.heard) > 0).all())
                    self.assertTrue((found.heard[::960] >= found.received[::960] - 1e-6).all())
            self.assertEqual(found.origin_ms, 5000)
            # A reordered first packet starts the floor, but nothing plays before it is here.
            for arrivals, floor, first in (((30, 10), 60, 70), ((90, 10), 60, 90), ((30, 10), 0, 30)):
                path.write_text(json.dumps(dict(origin_ms=0, received=[dict(sample=960 * i, received_ms=at) for i, at in enumerate(arrivals)])))
                self.assertEqual(agent_clock(path, 1920, floor).heard[0], first)

    def test_receipts_need_an_observed_floor_and_no_other_clock(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "timestamps.json"
            receipts = dict(origin_ms=0, received=[dict(sample=0, received_ms=5)])
            path.write_text(json.dumps(receipts))
            with self.assertRaisesRegex(ValueError, "invalid voice timestamps"):
                agent_clock(path, 960, 0)  # Epoch 3 has no playout clock to fall back on.
            with voice_epoch(4):
                for floor in (None, -1, 0.5, True):
                    with self.subTest(floor=floor), self.assertRaisesRegex(ValueError, "playout floor"):
                        agent_clock(path, 960, floor)
                for bad in ([], None, [dict(sample=1, received_ms=5)], [dict(sample=0, received_ms=math.nan)],
                            [dict(sample=0, received_ms=5)] * 2, [dict(sample=0, received_ms=5), dict(sample=960, received_ms=5)]):
                    path.write_text(json.dumps(dict(receipts, received=bad)))
                    with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, "receipts"):
                        agent_clock(path, 960, 0)
                path.write_text(json.dumps(dict(receipts, audio=[dict(sample=0, capture_ms=5)])))
                with self.assertRaisesRegex(ValueError, "leave its playout clock"):
                    agent_clock(path, 960, 0)
                path.write_text(json.dumps(dict(origin_ms=0, received=[])))
                self.assertEqual(len(agent_clock(path, 0, 0).heard), 0)
                # A browser's hand-offs are all it can observe.
                path.write_text(json.dumps(dict(origin_ms=0, audio=[dict(sample=0, capture_ms=5)])))
                found = agent_clock(path, 960)
                np.testing.assert_array_equal(found.heard, _clock(path, 960)[0])
                self.assertIs(found.received, found.heard)
        # The agent's floor counts, whatever the caller's is. Null means that its stack applies none.
        self.assertEqual(playout_floor(dict(min_latency_ms=200, agent=dict(min_latency_ms=60))), 60)
        self.assertEqual(playout_floor(dict(min_latency_ms=200, agent=dict(min_latency_ms=None))), 0)
        with self.assertRaises(KeyError):
            playout_floor(dict(min_latency_ms=200, agent={}))

    def test_speech_arrives_with_the_chunk_that_ends_it(self):
        reference = fixture()[: 96 * 960]
        corpus = {"transcript": "hello", "speech_windows_ms": [[0, 1900]]}
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "timestamps.json"

            def lateness(epoch, lookahead, late=lambda at: at + 30, floor=0):
                """Grade a codec that delays speech by its look-ahead, so steps straddle chunks."""
                capture = np.pad(reference, (lookahead, 960 - lookahead))
                arrivals = [late(20 * (i + 1)) for i in range(len(capture) // 960)]
                log = dict(origin_ms=1000, received=[dict(sample=960 * i, received_ms=1000 + at) for i, at in enumerate(arrivals)])
                if epoch < 4:
                    log["audio"] = [dict(sample=960 * i, capture_ms=1000 + at) for i, at in enumerate(played_out(arrivals, floor))]
                path.write_text(json.dumps(log))
                with voice_epoch(epoch):
                    scores, _ = score_uplink(reference, capture, corpus, hypothesis="hello", timestamps=path, min_latency_ms=floor)
                return scores["speech_arrived_ms"], scores["end_of_turn_ms"]

            burst = lambda at: at + 30 if at < 500 else max(at + 30, 2100)
            # The last speech starts at 1890 ms. 312 samples is libopus's look-ahead, and 480 puts the step across no edge.
            for lookahead in (0, 120, 312, 480, 700):
                with self.subTest(lookahead=lookahead):
                    arrived, heard = lateness(4, lookahead)
                    self.assertAlmostEqual(arrived, heard, delta=1e-6)
                    self.assertAlmostEqual(heard, 50 + lookahead / 48, delta=0.1)
                    arrived, heard = lateness(4, lookahead, burst)
                    self.assertLess(arrived, heard - 500)
                    # A floor delays what the agent hears, and not what reached it.
                    floored = lateness(4, lookahead, floor=60)
                    self.assertAlmostEqual(floored[1], 110 + lookahead / 48, delta=0.1)
                    self.assertAlmostEqual(floored[0], floored[1] - 60, delta=1e-6)
                    # Epoch 3 is published, so it keeps taking the step's place in its chunk for a wait.
                    arrived, heard = lateness(3, lookahead)
                    self.assertAlmostEqual(heard - arrived, (480 + lookahead) % 960 / 48, delta=0.1)

    def test_all_prior_schema_versions_remain_readable(self):
        self.assertEqual((SCHEMA_VERSION, EPOCH), (20, 3))
        self.assertEqual(SUPPORTED_SCHEMA_VERSIONS, tuple(range(1, max(epoch.schema_version for epoch in registry.EPOCHS.values()) + 1)))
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
        with self.assertRaisesRegex(ValueError, "corpus_manifest_sha256"):
            validate(dict(report, schema_version=7, **provenance))
        for version in range(7, 15):
            validate(dict(report, schema_version=version, corpus_manifest_sha256=VOICE_MANIFEST[1], **provenance))
        perceptual_section = dict(section, clicks=0, buzz_ms=0.0, true_peak_dbtp=0.0, clipped_samples=0,
                                  loudness_lufs=-23.0, dnsmos_sig=3.0, dnsmos_bak=3.0, dnsmos_ovr=3.0)
        validate(dict(report, schema_version=15, scenario="clean", uplink=perceptual_section,
                      corpus_manifest_sha256=VOICE_MANIFEST[1], **provenance,
                      dnsmos_model_sha256=perceptual.DNSMOS_MODEL[1]))
        current = dict(report, schema_version=19, scenario="clean", downlink=perceptual_section,
                       uplink={**perceptual_section, "trailing_lost_ms": 0, "end_of_turn_ms": 20},
                       corpus_manifest_sha256=VOICE_MANIFEST[1], **provenance,
                       dnsmos_model_sha256=perceptual.DNSMOS_MODEL[1])
        for version in (16, 17, 18, 19):
            validate(dict(current, schema_version=version))
        # Epoch 2 began at schema 19.
        validate(dict(current, epoch=2))
        for epoch, version in ((2, 18), (0, 19), (3, 19), (4, 20), (None, 19)):
            with self.subTest(epoch=epoch, version=version), self.assertRaisesRegex(ValueError, "unsupported voice report schema"):
                validate(dict(current, epoch=epoch, schema_version=version))
        # Epoch 3 began at schema 20, which says when the last speech arrived.
        arrived = lambda value, **turn: dict(current, epoch=3, schema_version=20, uplink={**current["uplink"], **turn, "speech_arrived_ms": value})
        validate(arrived(20))
        for example in (current, arrived(20)):
            for side in ("uplink", "downlink"):
                with self.subTest(side=side), self.assertRaisesRegex(ValueError, "both uplink and downlink"):
                    validate({k: v for k, v in example.items() if k != side})
        validate(arrived(-1))
        validate(arrived(None, end_of_turn_ms=None, trailing_lost_ms=200))
        for bad in (dict(current, epoch=3, schema_version=20), arrived(21), arrived(None), arrived(math.nan), arrived(True),
                    arrived(5, end_of_turn_ms=None, trailing_lost_ms=200)):
            with self.subTest(bad=bad["uplink"]), self.assertRaisesRegex(ValueError, "speech_arrived_ms"):
                validate(bad)
        with self.assertRaisesRegex(ValueError, "end_of_turn_ms"):
            validate({**current, "uplink": {**current["uplink"], "end_of_turn_ms": None, "trailing_lost_ms": 100}})
        validate({**current, "uplink": {**current["uplink"], "end_of_turn_ms": None, "trailing_lost_ms": 200}})
        validate({**current, "uplink": {**current["uplink"], "end_of_turn_ms": None, "trailing_lost_ms": 0, "speech_coverage_pct": 0}})
        with self.assertRaisesRegex(ValueError, "received speech"):
            validate({**current, "uplink": {**current["uplink"], "speech_coverage_pct": 0}})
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
            result, _ = score_downlink(reference, captured, 70 + np.arange(len(captured)) / 48, Path(directory), corpus=VOICE_PILOT, burst_origin_ms=0)
        self.assertGreaterEqual(result["underruns"], 1)
        self.assertGreater(result["silence_pct"], 0)

    def test_added_delay_is_the_peak_past_the_first_speech(self):
        reference = fixture(96_000)
        clock = np.arange(len(reference)) / 48

        def grade(capture, times, schema=21, **options):
            with tempfile.TemporaryDirectory() as directory, patch.object(score, "SCHEMA_VERSION", schema), patch.object(audio, "visqol", return_value=None):
                return score_downlink(reference, capture, times, Path(directory), burst_origin_ms=0, corpus=VOICE_PILOT, **options)[0]

        for base in (0, 70, 4000):
            for origin in (0, 12_345):
                for wait in (0, 300, 1500):
                    # Speech from 1 s on plays later, and nothing is lost.
                    result = grade(reference, base + clock + wait * (clock >= 1000), clock_origin_ms=origin)
                    with self.subTest(base=base, origin=origin, wait=wait):
                        self.assertAlmostEqual(result["added_delay_ms"], wait, places=6)
                        self.assertEqual(result["speech_coverage_pct"], 100)
        # It is what the reply fell behind by at worst, even if it caught up again.
        recovers = 70 + clock + 400 * ((clock >= 800) & (clock < 1200))
        self.assertAlmostEqual(grade(reference, np.maximum.accumulate(recovers))["added_delay_ms"], 400, delta=1)
        silent = grade(np.zeros_like(reference), 70 + clock)
        self.assertEqual((silent["added_delay_ms"], silent["ttfa_ms"]), (None, None))
        self.assertNotIn("added_delay_ms", grade(reference, 70 + clock, schema=20))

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
            metadata={"rebind_ms": 750, "rebind_window_ms": 500},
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
            metadata={"rebind_ms": 750, "rebind_window_ms": 500},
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
        cases = [*((ms, 0) for ms in self.TAILS), (6460, 1), (6460, 479), (6400, 240), (110, 3)]
        fixtures = [self.tail_fixture(*case) for case in cases]
        results = POOL.map(uplink, (stamped for *_, stamped in fixtures), (np.pad(stamped, (960, 960)) for *_, stamped in fixtures))
        for (ms, extra), (speech, pilot, stamped), (scores, details) in zip(cases, fixtures, results, strict=True):
            with self.subTest(ms=ms, extra=extra):
                clean = details["clean"][960:-960]
                np.testing.assert_array_equal(clean, speech)
                self.assertEqual(details["latency_ms"], [20.0] * (ms // 10))
                self.assertEqual(scores["audio_coverage_pct"], 100)
                tail = slice(-(len(stamped) % 4800 or 4800), None)
                correlation = clean[tail] @ pilot[tail] / (np.linalg.norm(clean[tail].astype(float)) * np.linalg.norm(pilot[tail]))
                # Independent noise averages out over the 8-sample chips.
                self.assertLess(abs(correlation), 4 / np.sqrt(len(clean[tail]) / 8))

    def test_partial_block_fitted_gain(self):
        jobs = []
        for ms in self.TAILS:
            _, pilot, stamped = self.tail_fixture(ms)
            tail = len(stamped) // 4800 * 4800
            # A pilot-only tail has no speech to project, so nothing remains.
            silent = np.r_[stamped[:tail], pilot[tail:]]
            jobs += (stamped, np.rint(stamped * 0.5).astype(np.int16)), (silent, silent // 2)
        results = [details["clean"] for _, details in POOL.map(uplink, *zip(*jobs), repeat(None), repeat(dict(scenario="aec")))]
        for ms, (stamped, capture), clean, silent in zip(self.TAILS, jobs[::2], results[::2], results[1::2], strict=True):
            with self.subTest(ms=ms):
                _, pilot, _ = self.tail_fixture(ms)
                tail = len(stamped) // 4800 * 4800
                for start in range(tail, len(stamped), 480):
                    step = slice(start, start + 480)
                    expected, *_ = np.linalg.lstsq(pilot[step, None].astype(float), capture[step].astype(float), rcond=None)
                    np.testing.assert_allclose(clean[step], capture[step] - expected * pilot[step], atol=1)
                    # Truncating to int16 biases the projection by under one unit.
                    self.assertLess(abs(clean[step] @ pilot[step]) / 480 / 400, 1)
                self.assertFalse(silent[tail:].any())

    def test_downlink_partial_block_is_scored(self):
        for ms in (8090, 8010):
            with self.subTest(ms=ms), tempfile.TemporaryDirectory() as directory:
                _, _, stamped = self.tail_fixture(ms, 5)
                with patch("grader.audio.subprocess.run"), patch("grader.audio.csv.DictReader", return_value=[{"moslqo": "5"}]):
                    Path(directory, "scores.csv").touch()
                    scores, latency = score_downlink(stamped, stamped, np.arange(len(stamped)) / 48, Path(directory), corpus=VOICE_PILOT, burst_origin_ms=0)
                self.assertEqual(latency, [0.0] * (ms // 10))
                self.assertEqual(scores["audio_coverage_pct"], 100)

    def test_missing_partial_block_is_not_fabricated(self):
        cases = list(product((6460, 7970, 6080), ("zero", "truncate", "noise"), ("clean", "aec")))
        jobs = []
        for ms, damage, scenario in cases:
            _, _, stamped = self.tail_fixture(ms, 100)
            tail = ms // 100 * 4800
            capture = stamped.copy()
            if damage == "zero":
                capture[tail:] = 0
            elif damage == "truncate":
                capture = capture[:tail]
            else:
                capture[tail:] = np.random.default_rng(3).normal(0, 2500, len(capture) - tail)
            jobs.append((stamped, capture, dict(transcript="hello", speech_windows_ms=[[0, ms]]), dict(scenario=scenario)))
        for (ms, damage, scenario), (_, capture, *_), (scores, details) in zip(cases, jobs, POOL.map(uplink, *zip(*jobs)), strict=True):
            with self.subTest(ms=ms, damage=damage, scenario=scenario):
                tail = ms // 100 * 4800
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
        cases = ((190, 110), (190, 170), (6460, 6430), (6460, 6440), (6460, 6390), (6460, 6400))
        fixtures = [(*self.tail_fixture(ms), slice(gap * 48, gap * 48 + 480)) for ms, gap in cases]
        results = POOL.map(uplink, (stamped for *_, stamped, _ in fixtures), (np.delete(stamped, lost) for *_, stamped, lost in fixtures))
        for (ms, gap), (speech, *_, lost), (_, details) in zip(cases, fixtures, results, strict=True):
            with self.subTest(ms=ms, gap=gap):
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


def spoken(seconds=3):
    """Synthesize speech: voicing over a low hum, fricatives and true pauses, then stamp it."""
    rng = np.random.default_rng(11)
    count = seconds * 48_000
    time = np.arange(count) / 48_000
    pitch = 125 + 20 * np.sin(2 * np.pi * 0.7 * time)
    phase = 2 * np.pi * np.cumsum(pitch) / 48_000
    voiced = sum(np.cos(k * phase + k * k) * (1 / k + np.exp(-((k * 125 - 600) / 250) ** 2) + np.exp(-((k * 125 - 1800) / 400) ** 2))
                 for k in range(1, 40))
    # Real microphones carry room rumble, whose phase Opus `voip` mode changes.
    hiss = np.convolve(rng.normal(0, 1, count), [1, -2, 1], "same") + 8 * np.sin(2 * np.pi * 70 * time)
    # Each second holds 640 ms of voicing, 200 ms of a fricative and a 160 ms pause.
    place = np.arange(count) % 48_000
    edges = np.convolve(place < 640 * 48, np.hanning(960) / np.hanning(960).sum(), "same")
    fricative = (place >= 640 * 48) & (place < 840 * 48)
    speech = np.rint(2000 * voiced * edges * (place < 840 * 48) + 250 * hiss * fricative).astype(np.int16)
    speech[place >= 840 * 48] = 0
    return speech, np.clip(speech + pilot(count, VOICE_PILOT), -32768, 32767).astype(np.int16)
class VoiceTracking(unittest.TestCase):
    """Check that only speech that arrived earns coverage."""

    @classmethod
    def setUpClass(cls):
        cls.speech, cls.stamped = spoken()
        cls.steps = _active_steps(_activity(cls.stamped, VOICE_PILOT))

    def each(self, function, *columns):
        """Run a module function once per case in a small process pool."""
        return POOL.map(function, repeat(self.stamped), repeat(self.speech), repeat(self.steps), *columns)

    def coverage(self, capture, locate=None):
        clock = np.arange(len(capture)) / 48
        matches = locate(self.stamped, capture, clock) if locate else align.locate(self.stamped, self.speech, capture, clock)
        heard = np.zeros(len(self.steps), dtype=bool)
        heard[[sample // STEP for sample in matches]] = True
        return 100 * heard[self.steps].mean(), matches

    def test_locate_frontier_matches_quadratic_reference(self):
        rng = np.random.default_rng(19)
        nodes = []
        for step in range(90):
            for _ in range(rng.integers(1, 4)):
                position = step * STEP + int(rng.integers(-2 * STEP, 8 * STEP))
                nodes.append((step, position, float(rng.uniform(0.5, 1))))

        steps, positions, scores = (np.array(column) for column in zip(*nodes))
        offsets = positions - steps * STEP
        totals = scores.copy()
        previous = np.full(len(nodes), -1)
        for node, first in enumerate(np.searchsorted(steps, steps)):
            later = np.clip(np.ceil((offsets[node] - offsets[:first] - align.JITTER) / STEP), 0, 4)
            before = np.where(positions[:first] + STEP - align.JITTER <= positions[node], totals[:first] - later, 0)
            if len(before) and before.max() > 0:
                previous[node] = before.argmax()
                totals[node] += before.max()
        expected = {}
        node = int(totals.argmax())
        while node >= 0:
            expected[int(steps[node]) * STEP] = int(positions[node])
            node = previous[node]

        with patch.object(align, "_nodes", return_value=nodes), patch.object(align, "_spliced", return_value={}):
            self.assertEqual(align.locate(np.zeros(STEP), np.zeros(STEP), np.zeros(STEP), np.zeros(STEP)), expected)

    def test_voip_mode_is_heard(self):
        captures = list(POOL.map(calibrate.opus, repeat(self.stamped), calibrate.VOIP_KBPS, repeat("voip")))
        for kbps, capture in zip(calibrate.VOIP_KBPS, captures, strict=True):
            with self.subTest(kbps=kbps):
                self.assertGreaterEqual(self.coverage(capture)[0], 98)
                # Full-band correlation loses the same audio, which voided every WebRTC row.
                self.assertLess(self.coverage(capture, full_band_locate)[0], 98)
        self.assertGreaterEqual(self.coverage(calibrate.pcm24(self.stamped))[0], 98)

    def test_epoch_four_opus_pilot_round_trip_has_no_buzz(self):
        # Voice calibration repeats this on every pinned speech clip.
        speech, _ = spoken(1)
        corpus = {"pilot_chip_samples": 9, "pilot_seed": 1, "pilot_amplitude": 400}
        stamped = np.clip(speech.astype(np.int32) + audio.pilot(len(speech), corpus), -32768, 32767).astype(np.int16)
        capture = calibrate.opus(stamped, 48)
        matches, _ = _alignment(stamped, capture, np.arange(len(capture)) / 48, corpus)
        self.assertEqual(perceptual.artifacts(audio.cancel_matches(capture, stamped, matches, corpus)), (0, 0.0))

    def test_time_stretch_is_heard_once(self):
        captures = list(POOL.map(calibrate.time_stretch, repeat(self.stamped), calibrate.STRETCHES))
        for rate, capture in zip(calibrate.STRETCHES, captures, strict=True):
            with self.subTest(rate=rate):
                self.assertGreater(abs(1 - len(capture) / len(self.stamped)), abs(rate) / 4)
                coverage, matches = self.coverage(capture)
                self.assertGreaterEqual(coverage, 98)
                samples, positions = np.array(sorted(matches.items())).T
                self.assertTrue((np.diff(positions) > 0).all())
                # Playout may be shared around splices only, at most one per 50 ms.
                shared = np.flatnonzero(np.diff(positions) < STEP - align.JITTER)
                self.assertLessEqual(len(shared), 3 * len(samples) / align.SPLICE_STEPS)
                self.assertEqual(rate < 0, not len(shared))

    def test_faked_speech_is_not_credited(self):
        row = calibrate.alignment_row(("synthetic", self.stamped, VOICE_PILOT), include_stretch=False, run=POOL.map)
        self.assertEqual({(item["kind"], item["length_ms"]) for item in row["losses"]},
                         {(kind, ms) for kind in ("opus PLC", "repeat", "comfort noise", "zeroed", "spliced out") for ms in (20, 40, 100, 500)})
        self.assertEqual(calibrate.credit_failures([row]), [])
        for item in row["losses"]:
            with self.subTest(**item):
                self.assertGreater(item["replaced"], 0)
                self.assertLess(item["coverage_pct"], 98)

    def waiting(self, capture, waits):
        """Match a capture whose clock waits by {sample: ms}. Return the lost steps and each step's latency."""
        clock = np.arange(len(capture)) / 48
        for sample, ms in waits.items():
            clock[sample:] += ms
        matches = align.locate(self.stamped, self.speech, capture, clock)
        lost = {step for step in np.flatnonzero(self.steps) if step * STEP not in matches}
        return lost, {sample // STEP: clock[position] - sample / 48 for sample, position in matches.items()}

    def test_late_packet_loses_nothing_it_carried(self):
        # Inside a spoken step, as Opus lookahead puts every packet boundary.
        spoken = [int(step) for step in np.flatnonzero(self.steps)[20:-20:25]]
        waits = (0.03, 0.5, 1.9)
        results = POOL.map(waiting_case, ((self.stamped, self.speech, self.steps, {step * STEP + 200: ms for step in spoken}) for ms in waits))
        for ms, (lost, latency) in zip(waits, results, strict=True):
            with self.subTest(ms=ms):
                self.assertEqual(lost, set())
                # Each wait delays all later speech for good.
                for count, step in enumerate(spoken, 1):
                    self.assertAlmostEqual(latency[step + 1], count * ms, delta=0.2)


    def test_exact_wait_breaks_a_step_from_epoch_four(self):
        pcm = fixture(audio.BLOCK)
        blocks = [dict(sample=0, capture_ms=21), dict(sample=240, capture_ms=28)]
        clock, _ = voice_clock._handoffs(dict(origin_ms=0, audio=blocks), len(pcm))
        for epoch in (1, 2, 3, 4):
            with self.subTest(epoch=epoch), voice_epoch(epoch):
                matches, latency = voice_clock._alignment(pcm, pcm, clock, VOICE_PILOT)
                self.assertEqual(latency, [21 if epoch < 4 else None] + [23] * 9)
                self.assertEqual(full_band_locate(pcm, pcm, clock, round_wait=epoch >= 4), matches)

    def test_stall_loses_the_step_it_interrupts(self):
        step = int(np.flatnonzero(self.steps)[60])
        # Waits add up within a step.
        cases = [*({step * STEP + 200: ms} for ms in (2.1, 10, 500)), {step * STEP + 100: 1.2, step * STEP + 300: 1.2}]
        for waits, (lost, _) in zip(cases, self.each(waiting, repeat(self.stamped), cases), strict=True):
            with self.subTest(waits=waits):
                self.assertEqual(lost, {step})

    def test_short_wait_hides_no_lost_packet(self):
        step = int(np.flatnonzero(self.steps)[60])
        start, losses = step * STEP + 200, (2.5, 10, 20)
        captures = [np.delete(self.stamped, slice(start, start + round(ms * 48))) for ms in losses]
        # What follows a lost packet may play at once, a little late, or after the whole gap.
        results = zip(losses, *(self.each(waiting, captures, waits) for waits in (
            repeat({}), repeat({start: 1.9}), [{start: ms} for ms in losses])), strict=True)
        for ms, (gapless, _), (late, _), (whole, _) in results:
            with self.subTest(ms=ms):
                self.assertTrue(ms < 10 or gapless)
                self.assertLessEqual(gapless, late)
                self.assertLessEqual(gapless | {step}, whole)

    def test_truncation_loses_every_missing_step(self):
        end = 103_000
        _, matches = coverage(self.stamped, self.speech, self.steps, self.stamped[:end])
        self.assertLessEqual(max(matches) + STEP, end)
        self.assertEqual(set(matches.values()), {sample for sample in range(0, end - STEP + 1, STEP)})

    def test_splice_needs_repeating_speech(self):
        # Removing one exact pitch period is inaudible. Removing as much of a fricative is not.
        voiced, fricative = 12_000, 34_000
        lag = max(range(*align.PERIOD), key=lambda lag: np.corrcoef(self.speech[voiced:voiced + lag], self.speech[voiced + lag:voiced + 2 * lag])[0, 1])
        cases = (voiced, 0), (fricative, 1)
        results = self.each(coverage, [np.delete(self.stamped, slice(start, start + lag)) for start, _ in cases])
        for (start, lost), (_, matches) in zip(cases, results, strict=True):
            with self.subTest(start=start):
                missing = set(range(start // STEP - 2, start // STEP + 4)) - {sample // STEP for sample in matches}
                self.assertGreaterEqual(len(missing), lost)
                self.assertEqual(bool(missing), bool(lost))

    def test_shared_playout_is_used_once(self):
        matches = {0: 0, 480: 300, 960: 780}
        reference = np.zeros(1440, dtype=np.int16)
        clean = audio.cancel_matches(np.zeros(1260, dtype=np.int16), reference, matches, VOICE_PILOT)
        np.testing.assert_array_equal(np.abs(clean), 400)
        # The fitted gain also skips playout another step already cleaned.
        fitted = audio.cancel_matches(pilot(1260, VOICE_PILOT), pilot(1440, VOICE_PILOT), {0: 0, 480: 300}, VOICE_PILOT, fit_gain=True)
        self.assertFalse(fitted[:480].any())

        reference, capture = np.arange(96_000, dtype=np.int16), np.arange(96_000, dtype=np.int16)[::-1]
        matches = {sample: sample - 180 * (sample >= 48_000) for sample in range(0, 96_000, STEP)}
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "scores.csv").write_text("moslqo\n4\n")
            with patch("grader.audio.subprocess.run"):
                self.assertEqual(visqol(reference, capture, matches, root), 4)
            np.testing.assert_array_equal(read_wav(root / "deg.wav"), capture[:-180])
            # The reference loses the shared 180 samples in one cut, so a removed pitch period leaves no click.
            half = 48_000 - STEP + (2 * STEP - 180) // 2
            np.testing.assert_array_equal(read_wav(root / "ref.wav"), np.delete(reference, slice(half, half + 180)))

    def test_silence_counts_only_against_speech(self):
        steps = np.repeat([True, False, True], 50)
        clock = np.arange(150 * STEP) / 48
        def score(capture, latency, clock=clock):
            return _interruptions(steps, capture, clock, latency)
        loud = np.full(150 * STEP, 1000, dtype=np.int16)
        paused = loud.copy()
        paused[50 * STEP:100 * STEP] = 0
        self.assertEqual(score(paused, [0.0] * 150), (0, 0))
        lost = paused.copy()
        lost[10 * STEP:20 * STEP] = 0
        self.assertEqual(score(lost, [0.0] * 10 + [None] * 10 + [0.0] * 130), (10, 1))
        # A 500 ms stall inside a word is silence even though every step eventually plays.
        stalled = clock + 500 * (np.arange(len(clock)) >= 20 * STEP)
        silence, underruns = score(paused, [0.0] * 20 + [500.0] * 130, stalled)
        self.assertAlmostEqual(silence, 100 * 50 / 150)
        self.assertEqual(underruns, 1)
        # A missing tail and a missing capture are charged.
        self.assertEqual(score(paused[:120 * STEP], [0.0] * 120 + [None] * 30, clock[:120 * STEP]), (30, 1))
        self.assertEqual(score(np.zeros_like(loud), [None] * 150), (100, 2))

    def test_lossless_pcm_outscores_lossy_opus(self):
        lossless, lossy, narrow = POOL.map(downlink_mos, repeat(self.stamped), (
            calibrate.pcm24(self.stamped), calibrate.opus(self.stamped, 32), calibrate.opus(self.stamped, 8, "voip")))
        self.assertGreater(lossless, lossy)
        self.assertGreaterEqual(lossless, calibrate.POLICY["min_visqol_mos"])
        self.assertLess(narrow, calibrate.POLICY["min_visqol_mos"])


class CorpusFixture(unittest.TestCase):
    @staticmethod
    def pilot_chip_samples():
        return registry.policy().get("pilot_chip_samples", 8)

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
        stamp_voice(self.manifest, self.files, first, self.pilot_chip_samples())
        stamp_voice(self.manifest, self.files, second, self.pilot_chip_samples())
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
        stamp_voice(self.manifest, self.files, first, self.pilot_chip_samples())
        capture = self.root / "capture"
        capture.mkdir()
        write_wav(capture / "audio.wav", read_wav(first / "caller-turn-01.wav"))
        write_wav(capture / "downlink.wav", read_wav(first / "downlink-reply-01.wav"))
        for name in ("timestamps.json", "downlink_timestamps.json"):
            (capture / name).write_text(json.dumps(dict(origin_ms=0, audio=[dict(sample=0, capture_ms=0)])))
        (capture / "metadata.json").write_text(json.dumps(dict(scenario="clean", burst_origin_ms=0,
            uplink_asset_id="caller-turn-01", downlink_asset_id="downlink-reply-01")))
        corpus = json.loads((first / "corpus.json").read_text())
        prompt = next(asset for asset in corpus["assets"] if asset["id"] == "caller-turn-01")
        prompt.update(transcript="Hello!", normalized_transcript="hello")
        provenance = dict(text_normalizer_version=TEXT_NORMALIZER_VERSION, asr_model_sha256=ASR_MODEL_SHA256, corpus_manifest_sha256=VOICE_MANIFEST[1])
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
        (first / "corpus.json").write_text(json.dumps(dict(corpus, manifest_sha256="0" * 64)))
        with self.assertRaisesRegex(ValueError, "stamp it again"):
            grade(first, capture, self.root / "stale")
        self.assertEqual({path.name for path in output.iterdir()}, set(EVIDENCE))

    def conversation(self, *, partial=False, timed=False, overlap_only=False):
        self.capture = self.root / "capture"
        self.capture.mkdir()
        self.stamped = self.root / "stamped"
        self.meta = dict(scenario="aec", render_tap=True, acoustic_delay_ms=20, far_lead_ms=0, burst_origin_ms=990,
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
            render[200 * 48:] = 0
            self.meta["acoustic_delay_ms"] = 200
        write_wav(self.files["caller-turn-01"], near)
        write_wav(self.files["downlink-reply-01"], render)
        write_wav(self.files["rir-small-room"], np.array([16384]))
        stamp_voice(self.manifest, self.files, self.stamped, self.pilot_chip_samples())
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

    def run_grade(self, mic, name="result", lead_in=130):
        output = self.root / name
        write_wav(self.capture / "audio.wav", np.pad(mic, (lead_in * 48, 0)))
        (self.capture / "metadata.json").write_text(json.dumps(self.meta))
        with patch("grader.voice.score.transcribe", return_value=self.asr) as oracle:
            grade(self.stamped, self.capture, output)
            oracle.assert_called_once()
        rows = [json.loads(line) for line in (output / "voice-timeline.jsonl").read_text().splitlines()]
        return json.loads((output / "report.json").read_text()), rows

    def clip(self, name):
        """Return the two channels of a clip that run_grade wrote."""
        with wave.open(str(self.root / "result" / name)) as file:
            return np.frombuffer(file.readframes(file.getnframes()), "<i2").reshape(-1, 2).T

    def test_recognizer_reuses_model_but_not_streams(self):
        sherpa = Mock()
        load = sherpa.OfflineRecognizer.from_transducer
        with patch.dict("sys.modules", sherpa_onnx=sherpa), patch.object(model, "model_dir", side_effect=lambda path: path):
            for cache in ("a", "a", "b"):
                model.transcribe(np.zeros(1600), self.root / cache)
        self.assertEqual(load.call_count, 2)
        self.assertEqual(load.return_value.create_stream.call_count, 3)

    def test_batch_matches_single_capture_evidence(self):
        self.conversation()
        self.run_grade(self.mic)
        outputs = [self.root / name for name in ("first", "second")]
        jobs = [(self.stamped, self.capture, output) for output in outputs]
        manifest, = manifests(self.root, jobs, 1)
        with patch("sys.argv", ["grade", "--batch", str(manifest)]), patch.object(score, "transcribe", return_value=self.asr):
            score.main()
        for output in outputs:
            self.assertEqual(calibrate.evidence_differences(self.root / "result", output), [])
        # The existing output fails the second job. No later capture should run.
        before, after = self.root / "before", self.root / "after"
        jobs = [(self.stamped, self.capture, output) for output in (before, outputs[0], after)]
        manifest, = manifests(self.root, jobs, 1)
        with patch("sys.argv", ["grade", "--batch", str(manifest)]), patch.object(score, "transcribe", return_value=self.asr):
            with self.assertRaisesRegex(ValueError, "output already exists"):
                score.main()
        self.assertTrue(before.exists())
        self.assertFalse(after.exists())

    def test_missing_voice_inputs(self):
        self.conversation()
        write_wav(self.capture / "audio.wav", self.mic)
        metadata = self.capture / "metadata.json"
        metadata.write_text(json.dumps({**self.meta, "scenario": "clean"}))
        output = self.root / "result"
        for name in ("metadata.json", "audio.wav", "timestamps.json", "downlink.wav", "downlink_timestamps.json"):
            path = self.capture / name
            saved = path.read_bytes()
            path.unlink()
            if output.exists():
                shutil.rmtree(output)
            expected = (ValueError, FileNotFoundError) if name == "audio.wav" else ValueError
            with self.subTest(name=name), self.assertRaises(expected):
                grade(self.stamped, self.capture, output)
            path.write_bytes(saved)
        write_wav(self.capture / "downlink.wav", np.empty(0))
        self.clock("downlink_timestamps.json", 990, [])
        with patch.object(score, "transcribe", return_value=self.asr), self.assertRaisesRegex(ValueError, "empty downlink"):
            grade(self.stamped, self.capture, output)
        write_wav(self.capture / "downlink.wav", self.render)
        self.clock("downlink_timestamps.json", 990, [(0, 990)])
        for key in ("scenario", "burst_origin_ms", "render_tap", "far_lead_ms", "acoustic_delay_ms", "enr_db"):
            metadata.write_text(json.dumps({k: v for k, v in self.meta.items() if k != key}))
            if output.exists():
                shutil.rmtree(output)
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, "missing or invalid|render_tap"):
                grade(self.stamped, self.capture, output)
        metadata.write_text(json.dumps(self.meta))
        for key in ("uplink_asset_id", "downlink_asset_id"):
            metadata.write_text(json.dumps({k: v for k, v in self.meta.items() if k != key}))
            if output.exists():
                shutil.rmtree(output)
            with self.subTest(key=key), self.assertRaises(ValueError):
                grade(self.stamped, self.capture, output)
        self.assertFalse(output.exists())

    def test_requires_stamped_pilot(self):
        self.conversation()
        path = self.stamped / "corpus.json"
        corpus = json.loads(path.read_text())
        for key in VOICE_PILOT:
            path.write_text(json.dumps({k: v for k, v in corpus.items() if k != key}))
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, key):
                self.run_grade(self.mic)
            path.write_text(json.dumps(corpus))
        for config in (None, {}, dict(VOICE_PILOT, pilot_chip_rate_hz=6001)):
            with self.subTest(config=config), self.assertRaises(ValueError):
                pilot(480, config)

    def test_rebind_requires_observed_time_and_word_onsets(self):
        self.conversation()
        self.meta.update(rebind_ms=250)
        for scenario in ("nat-rebind", "nat-rebind-max-150", "nat-rebind-max-3000"):
            self.meta["scenario"] = scenario
            with self.subTest(scenario=scenario), self.assertRaisesRegex(ValueError, "word_timestamps_ms"):
                self.run_grade(self.mic)
        self.assertFalse((self.root / "result").exists())

    def test_unrecovered_rebind_still_needs_a_reply(self):
        self.conversation(timed=True)
        self.meta.update(scenario="nat-rebind", rebind_ms=250, rebind_outage=True)
        write_wav(self.capture / "downlink.wav", np.empty(0))
        self.clock("downlink_timestamps.json", 990, [])
        for epoch in (3, 4):
            with self.subTest(epoch=epoch), voice_epoch(epoch), self.assertRaisesRegex(ValueError, "empty downlink"):
                self.run_grade(self.mic)

    def test_clips_keep_the_waits_and_both_turns(self):
        self.conversation()
        self.meta["scenario"] = "tts-blackout-500"
        # Neither end records while it waits. The last 300 ms of each turn come 2 s after the rest.
        half = 300 * 48
        self.clock("timestamps.json", 1000, [(0, 1080), (300, 3380)])
        self.clock("downlink_timestamps.json", 990, [(0, 1040), (300, 3340)])
        write_wav(self.capture / "downlink.wav", self.render)
        report, _ = self.run_grade(self.mic, lead_in=0)
        self.assertAlmostEqual(report["downlink"]["latency_ms"]["p99"], 2050)
        for name, sent, transit in (("conversation.wav", self.mic, 80), ("reply.wav", self.render, 50)):
            said, heard = self.clip(name)
            first, second = transit * 48, (transit + 2300) * 48
            np.testing.assert_array_equal(said[:len(sent)], sent)
            np.testing.assert_array_equal(heard[first:first + half], sent[:half])
            np.testing.assert_array_equal(heard[second:], sent[half:])
            self.assertFalse(heard[:first].any() or heard[first + half:second].any())
        reply = [json.loads(line) for line in (self.root / "result/reply-timeline.jsonl").read_text().splitlines()]
        self.assertEqual([row["sample_10ms"] for row in reply], list(range(60)))
        self.assertEqual({round(row["latency_ms"]) for row in reply if row["matched"]}, {50, 2050})

    def test_aec_clip_keeps_transit_and_reply_hides_its_delay(self):
        self.conversation()
        self.run_grade(self.mic)
        # Capture starts 50 ms before the caller, and 130 ms of silence leads in.
        np.testing.assert_array_equal(self.clip("conversation.wav")[1][80 * 48:], self.mic)
        reply = [json.loads(line) for line in (self.root / "result/reply-timeline.jsonl").read_text().splitlines()]
        self.assertEqual({row["latency_ms"] for row in reply}, {None})
        self.assertTrue(reply[5]["matched"])

    def test_stamped_aec_pass_through(self):
        self.conversation()
        report, rows = self.run_grade(self.mic + self.echo)
        aec = report["aec"]
        self.assertEqual(report["aecmos_model_sha256"], perceptual.AECMOS_MODEL[1])
        self.assertEqual((aec["aecmos_echo"], aec["aecmos_deg"]), (3.5, 4.1))
        for key in ("aecmos_echo", "aecmos_deg"):
            with self.assertRaisesRegex(ValueError, key):
                validate(dict(report, aec={**aec, key: None}))
        with self.assertRaisesRegex(ValueError, "aecmos_model_sha256"):
            validate(dict(report, aecmos_model_sha256=None))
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
        # The room's own device played the reply, so its timing compares with no other row.
        self.assertEqual([report["downlink"][key] for key in ("ttfa_ms", "latency_ms")], [None, None])
        self.assertEqual(report["downlink"]["speech_coverage_pct"], 100)
        self.assertEqual([r["sample_10ms"] for r in rows if r["aec_double_talk"]], list(range(20, 40)))
        self.assertEqual([r["sample_10ms"] for r in rows if r["aec_far_end_only"]], [*range(2, 20), *range(40, 52)])
        self.assertEqual(rows[20]["latency_ms"], 80)
        self.assertEqual(len(rows), 60)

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
        self.meta.update(rebind_ms=240, rebind_window_ms=20)
        mic = self.mic.copy()
        mic[:200 * 48] = 0  # ASR echo precedes the first pilot match.
        report, rows = self.run_grade(mic)
        self.assertEqual(report["uplink"]["rebind_wer"], 0)
        self.assertEqual(report["aec"]["entity_accuracy_pct"], 100)
        self.assertEqual(report["aec"]["double_talk_wer"], 0.25)
        self.assertAlmostEqual(report["aec"]["false_barge_in_rate_pct"], 100 / 30)
        self.assertEqual(rows[32]["aec_segment"], "inactive")

    def early_reply(self):
        """Interrupt a reply that started before the caller, whose echo is already in the room."""
        self.conversation()
        rng = np.random.default_rng(42)
        near = rng.choice([-1000, 1000], 600 * 48).astype(np.int16)
        near[:40 * 48] = near[240 * 48:] = 0
        render = rng.choice([-500, 500], 1500 * 48).astype(np.int16)
        write_wav(self.files["caller-turn-01"], near)
        write_wav(self.files["downlink-reply-01"], render)
        for asset in self.manifest["assets"]:
            if asset["id"] == "caller-turn-01":
                asset["speech_windows_ms"] = [[40, 240]]
        self.stamped = self.root / "early"
        stamp_voice(self.manifest, self.files, self.stamped, self.pilot_chip_samples())
        self.mic = read_wav(self.stamped / "caller-turn-01.wav")
        write_wav(self.capture / "downlink.wav", read_wav(self.stamped / "downlink-reply-01.wav"))
        self.clock("downlink_timestamps.json", 0, [(0, 0)])
        self.meta.update(acoustic_delay_ms=80, far_lead_ms=1000, enr_db=20 * np.log10(0.25).item())
        # The room halves the reply 80 ms after it plays.
        echo = np.pad(render[920 * 48:] // 2, (0, 20 * 48))
        self.asr["timestamps"] = [0.18, 0.2, 0.21, 0.24, 0.28, 0.33]
        return echo

    def test_aec_keeps_the_echo_of_an_earlier_reply(self):
        echo = self.early_reply()
        report, rows = self.run_grade(self.mic + echo, "echo")
        self.assertAlmostEqual(report["aec"]["erle_db"], 0, delta=0.1)
        # The caller speaks from 40 ms, before any audio rendered after 0 ms could return.
        self.assertEqual([row["sample_10ms"] for row in rows if row["aec_double_talk"]], list(range(4, 24)))
        self.assertEqual([row["sample_10ms"] for row in rows if row["aec_far_end_only"]], [*range(4), *range(24, 58)])
        report, _ = self.run_grade(self.mic, "cancelled")
        self.assertGreater(report["aec"]["erle_db"], 50)

    def test_aec_rejects_a_truncated_microphone(self):
        self.early_reply()
        with self.assertRaisesRegex(ValueError, "does not span"):
            self.run_grade(self.mic[:300 * 48])
        # Recording starts 20 ms into the call, still with 80 ms of transit.
        self.clock("timestamps.json", 1000, [(0, 1100)])
        with self.assertRaisesRegex(ValueError, "does not span"):
            self.run_grade(self.mic[20 * 48:], lead_in=0)
        self.assertFalse((self.root / "result").exists())

    def test_aec_capture_span_bounds_every_scored_step(self):
        active = np.zeros(100, dtype=bool)
        active[10:90] = True
        _check_capture_span(np.arange(105.0, 895.0), active)
        for clock in (np.arange(111.0, 895.0), np.arange(105.0, 889.0), np.empty(0)):
            with self.assertRaisesRegex(ValueError, "does not span"):
                _check_capture_span(clock, active)

    def test_aec_reply_must_lead_by_the_locked_interval(self):
        self.early_reply()
        for lead_ms in (900, 1100):
            self.meta["far_lead_ms"] = lead_ms
            self.run_grade(self.mic, f"accepted-{lead_ms}")
        for lead_ms, error in ((880, "880 ms before"), (1120, "1120 ms before"), ("1000", "invalid far_lead_ms"), (float("inf"), "invalid far_lead_ms")):
            with self.subTest(lead_ms=lead_ms), self.assertRaisesRegex(ValueError, error):
                self.meta["far_lead_ms"] = lead_ms
                self.run_grade(self.mic)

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
        self.meta.update(rebind_ms=350, rebind_window_ms=80)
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
    """Check the calibration runner on synthetic media."""

    SECRET = "zebra quartz"

    def setUp(self):
        super().setUp()
        for asset in self.manifest["assets"]:
            if asset["role"] in ("caller_prompt", "downlink_reply"):
                asset.update(transcript=self.SECRET, entities=self.SECRET.split())
                write_wav(self.files[asset["id"]], np.random.default_rng(5).normal(0, 2500, 160 * 48))

    def test_neutral_codec_commands(self):
        encode, decode = calibrate.opus_commands("in.wav", "x.opus", "out.wav", 48)
        self.assertEqual(encode, "ffmpeg -v error -i in.wav -c:a libopus -application audio -b:a 48k x.opus".split())
        self.assertIn("voip", calibrate.opus_commands("in.wav", "x.opus", "out.wav", 48, "voip")[0])
        self.assertEqual(decode, "ffmpeg -v error -i x.opus out.wav".split())

    def test_pilot_checks_catch_residue_and_fabricated_tails(self):
        stamp_voice(self.manifest, self.files, self.root / "ref", self.pilot_chip_samples())
        names = calibrate.CALLERS + calibrate.REPLIES
        raw = {name: read_wav(self.files[name]) for name in names}
        stamped = {name: read_wav(self.root / f"ref/{name}.wav") for name in names}
        stamped_corpus = json.loads((self.root / "ref/corpus.json").read_text())
        assets = {asset["id"]: asset for asset in stamped_corpus["assets"]}
        rows, failures = calibrate.pilot_checks(raw, stamped, assets)
        self.assertEqual(failures, [])
        self.assertEqual({(row["tail_ms"], row["zeroed_tail_coverage_pct"], row["truncated_tail_coverage_pct"]) for row in rows}, {(60, 62.5, 62.5)})
        residue = dict(raw, **{"caller-turn-01": np.r_[raw["caller-turn-01"][:-1], 9999]})
        rows, failures = calibrate.pilot_checks(residue, stamped, assets)
        self.assertEqual((rows[0]["mismatched_samples"], rows[0]["mismatched_tail_samples"], len(failures)), (1, 1, 1))
        # A scorer that credits audio it never received must be caught.
        with patch.object(calibrate, "score_uplink", lambda reference, _, asset, **options: score_uplink(reference, reference, asset, **options)):
            self.assertEqual(len(calibrate.pilot_checks(raw, stamped, assets)[1]), 2 * len(names))

    def test_rejection_checks_need_every_degraded_reply_below_the_floor(self):
        scores = {"opus-16": 4.4, "voip-16": 4.5, "telephone": None}
        degraded = {name: lambda samples, name=name: np.array([name]) for name in scores}
        def scored(reference, capture, *_, **__):
            return dict(visqol_mos=scores[str(capture[0])], speech_coverage_pct=99), {}
        stamped = dict.fromkeys(calibrate.REPLIES)
        with patch.object(calibrate, "REJECTED", degraded), patch.object(calibrate, "score_downlink", scored), \
                patch.dict(calibrate.POLICY, min_visqol_mos=4.5):
            rows, failures = calibrate.rejection_checks(stamped, stamped)
        self.assertEqual(len(rows), 6)
        self.assertEqual([failure.split(" ViSQOL")[0] for failure in failures],
                         [f"{name}: {condition}" for name in calibrate.REPLIES for condition in ("voip-16", "telephone")])

    def test_verification_detects_failures(self):
        section = dict(speech_coverage_pct=100, audio_coverage_pct=100, silence_pct=0, underruns=0)
        good = dict(uplink=dict(section, wer=0, entity_accuracy_pct=100, intelligible_turn_pct=100), downlink=dict(section, visqol_mos=4.7))
        self.assertEqual(calibrate.floor_failures(good), [])
        for side, key, bad in (("uplink", "wer", 0.21), ("uplink", "entity_accuracy_pct", 99), ("uplink", "intelligible_turn_pct", 0),
                               ("downlink", "visqol_mos", None), ("downlink", "visqol_mos", 2.7), ("uplink", "speech_coverage_pct", 97),
                               ("downlink", "silence_pct", 0.1), ("uplink", "underruns", 1)):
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
        (second / "reply.wav").write_text("diff")
        self.assertEqual(calibrate.evidence_differences(first, second), ["reply.wav"])


class Unanswered(CorpusFixture):
    """A call whose reply never came, as every adapter captures it."""

    def grade(self, backend=dict(profile="nat-rebind", rebinds=0), handoffs=(), samples=0):
        stamped, capture = self.root / "stamped", self.root / "capture"
        stamp_voice(self.manifest, self.files, stamped, self.pilot_chip_samples())
        capture.mkdir()
        shutil.copy(stamped / "caller-turn-01.wav", capture / "audio.wav")
        write_wav(capture / "downlink.wav", np.zeros(samples, "i2"))
        clock = [dict(sample=0, capture_ms=1000)] if samples else []
        (capture / "timestamps.json").write_text(json.dumps(dict(origin_ms=1000, audio=[dict(sample=0, capture_ms=1000)])))
        (capture / "downlink_timestamps.json").write_text(json.dumps(dict(origin_ms=1000, audio=clock)))
        (capture / "metadata.json").write_text(json.dumps(dict(
            scenario="nat-rebind", rebind_ms=250, burst_origin_ms=1000,
            uplink_asset_id="caller-turn-01", downlink_asset_id="downlink-reply-01")))
        if backend:
            (capture / "backend.json").write_text(json.dumps(backend))
            (capture / "adapter.json").write_text(json.dumps(dict(agent=dict(tts_handoff_ms=list(handoffs), min_latency_ms=None))))
        with patch("grader.voice.score.transcribe", return_value=dict(text="", tokens=[], timestamps=[])):
            grade(stamped, capture, self.root / "result")
        return json.loads((self.root / "result/report.json").read_text())

    def test_an_empty_reply_is_a_broken_capture_unless_the_evidence_explains_it(self):
        for change in (dict(backend=None), dict(backend=dict(profile="clean", rebinds=0)),
                       dict(backend=dict(profile="nat-rebind", rebinds=1), handoffs=[1])):
            with self.subTest(change), self.assertRaisesRegex(ValueError, "empty downlink"):
                self.grade(**change)
            shutil.rmtree(self.root / "stamped")
            shutil.rmtree(self.root / "capture")

    @unittest.skipIf(graded_outages("nat-rebind"), "this epoch grades it")
    def test_epoch_3_voids_a_call_that_never_recovers(self):
        with self.assertRaisesRegex(ValueError, "empty downlink"):
            self.grade()


@unittest.skipUnless(graded_outages("nat-rebind"), "only Epoch 4 and later grade a call that never recovers")
class StagedRebind(Unanswered):
    def test_an_unanswered_call_scores_as_total_silence(self):
        # The last 5 ms are no whole step, in the score or in the timeline.
        write_wav(self.files["downlink-reply-01"], np.resize(np.arange(4800, dtype="<i2"), 5040))
        report = self.grade()
        validate(report)
        down = report["downlink"]
        self.assertEqual([down[key] for key in ("speech_coverage_pct", "audio_coverage_pct", "silence_pct", "underruns", "clicks")],
                         [0, 0, 100, 0, 0])
        for key in ("ttfa_ms", "added_delay_ms", "visqol_mos", "loudness_lufs", "true_peak_dbtp", *perceptual.DNSMOS):
            self.assertIsNone(down[key], key)
        rows = [json.loads(line) for line in (self.root / "result/reply-timeline.jsonl").read_text().splitlines()]
        self.assertEqual([(row["sample_10ms"], row["matched"], row["latency_ms"]) for row in rows], [(i, False, None) for i in range(10)])
        with wave.open(str(self.root / "result/reply.wav")) as clip:
            pcm = np.frombuffer(clip.readframes(clip.getnframes()), "<i2").reshape(-1, 2)
        # The reply that was due is on the left. Nothing was heard on the right.
        self.assertTrue(pcm[:, 0].any())
        self.assertFalse(pcm[:, 1].any())


if __name__ == "__main__":
    unittest.main()
