"""Drive both MoQ JS rows through the production runner, namespaces and netem, without ASR or a corpus."""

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
from grader.voice.rir import convolve_rir
from grader.voice.score import _clock
from runner.test_voice import blame_host, good_report, idle_sample
from runner.voice import run
from runner.voice.matrix import AEC, POLICY, VoiceCell, scenario_policy

ROWS = ("moq-js-direct", "moq-js-relay")
SCENARIOS = ("clean", "pareto-1500-150", "pareto-1500-3000", "tts-blackout-500", "tts-blackout-2000", "nat-rebind", "cold-connect-200", "aec")


def stamp(_, source):
    """Write band-limited noise, which Opus keeps and no two spans share."""
    source.mkdir()
    assets = []
    # The utterance must outlast the 5 s address rotation, and the reply the loss as long as the pinned one does.
    for seed, (name, seconds) in enumerate(((POLICY["uplink_asset_id"], 6.5), (POLICY["downlink_asset_id"], 8))):
        noise = np.random.default_rng(seed).normal(0, 3000, int(seconds * RATE))
        write_wav(source / f"{name}.wav", np.clip(np.convolve(noise, np.ones(12) / 4, "same"), -32000, 32000))
        assets.append({"id": name, "path": f"{name}.wav"})
    room = np.zeros(RATE // 20)
    room[[0, 700, 2000]] = 16000, -6000, 3000
    write_wav(source / "room.wav", room)
    assets.append({"id": AEC["rir_asset_id"], "path": "room.wav"})
    (source / "corpus.json").write_text(json.dumps({"assets": assets}))


def latencies(source, work, key, capture, timestamps):
    """Return each matched 10 ms interval's latency, or None where it was lost."""
    reference, played = read_wav(source / f"{POLICY[key]}.wav"), read_wav(work / capture)
    clock, _ = _clock(work / timestamps, len(played))
    matches = locate(reference, played, clock)
    return [clock[matches[i]] - i / 48 if i in matches else None for i in range(0, len(reference), STEP)]


def offset(signal, reference):
    """Return where the reference best matches inside the signal, in milliseconds."""
    size = 1 << (len(signal) + len(reference)).bit_length()
    peak = int(np.fft.irfft(np.fft.rfft(signal, size) * np.conj(np.fft.rfft(reference, size)), size).argmax())
    return (peak if peak < size // 2 else peak - size) / 48


def grade(source, work, destination):
    destination.mkdir(parents=True)
    metadata = json.loads((work / "metadata.json").read_text())
    (destination / "report.json").write_text(json.dumps({**good_report(), "scenario": metadata["scenario"]}))
    evidence = {
        "up": latencies(source, work, "uplink_asset_id", "audio.wav", "timestamps.json"),
        "down": latencies(source, work, "downlink_asset_id", "downlink.wav", "downlink_timestamps.json"),
    }
    if metadata["scenario"] == "aec":
        microphone, near, speaker = (read_wav(path).astype(float) for path in (
            work / "audio.wav", source / f"{POLICY['uplink_asset_id']}.wav", work / "downlink.wav"))
        room = convolve_rir(speaker, read_wav(source / "room.wav"), metadata["acoustic_delay_ms"])
        events = {event["event"]: event["monotonic_ms"] for event in map(json.loads, (work / "caller.events.jsonl").read_text().splitlines())}
        spoke_at = events["utterance_started"]
        # Use what the speaker played, because the player may stretch the reply onto a new delay.
        clock, origin = _clock(work / "downlink_timestamps.json", len(speaker))
        spoken = spoke_at - offset(microphone, near)
        evidence["echo_ms"] = spoken + offset(microphone, room) - origin - clock[0]
        evidence["interrupted_ms"] = spoke_at - events["first_playout"]
        # Every recorded reflection has to reach the microphone before it closes.
        heard, spoke = (_clock(work / f"{name}timestamps.json", len(played))[0][-1] for name, played in (("", microphone), ("downlink_", speaker)))
        room_ms = metadata["acoustic_delay_ms"] + len(read_wav(source / "room.wav")) / 48
        evidence["mic_margin_ms"] = spoke_at + heard - (origin + spoke + room_ms)
    (destination / "evidence.json").write_text(json.dumps(evidence))
    for name in ("voice-timeline.jsonl", "transcript.json", "conversation.wav", "comparison.mp4"):
        (destination / name).write_bytes(b"test-only")


def coverage(latency):
    return 100 * sum(value is not None for value in latency) / len(latency)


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
        # Every call plays in real time in its own Chromium. All 16 at once starve each other's audio.
        with ThreadPoolExecutor(4) as pool:
            list(pool.map(run_cell, cells))

    def folder(self, row, scenario):
        return self.root / row / scenario / VoiceCell(row, scenario).path / "1"

    def read(self, row, scenario):
        return [json.loads((self.folder(row, scenario) / name).read_text()) for name in ("adapter.json", "impairment.report.json", "evidence.json")]

    def each(self, scenario, check):
        for row in ROWS:
            with self.subTest(row=row), blame_host([self.folder(row, scenario)]):
                check(*self.read(row, scenario))

    def test_clean(self):
        def check(manifest, report, evidence):
            for way in ("up", "down"):
                # The policy's own Clean floor.
                self.assertGreaterEqual(coverage(evidence[way]), POLICY["min_speech_coverage_pct"])
                # QUIC framing only adds to the payload that crossed netem.
                self.assertGreater(report["raw"]["raw"][way]["qdisc"]["bytes"], manifest["encoded_bytes"][way])
            self.assertEqual(manifest["dials"], [True])
            self.assertEqual(len(manifest["agent"]["peer_history"]), 1)
            # The 8 s reply arrived long before it finished playing.
            self.assertLess(manifest["agent"]["reply"]["delivered_ms"], 4000)

        self.each("clean", check)
        self.assertNotIn("agent.moq-relay", self.read("moq-js-direct", "clean")[0]["versions"])
        self.assertIn("agent.moq-relay", self.read("moq-js-relay", "clean")[0]["versions"])

    def test_max_latency_trades_loss_for_delay(self):
        for row in ROWS:
            scenarios = [f"pareto-1500-{budget}" for budget in (150, 3000)]
            with self.subTest(row=row), blame_host([self.folder(row, scenario) for scenario in scenarios]):
                (tight, _, lost), (loose, _, late) = (self.read(row, scenario) for scenario in scenarios)
                self.assertEqual([tight["agent"]["max_latency_ms"], loose["agent"]["max_latency_ms"]], [150, 3000])
                # A blackout longer than the budget costs the speech that outlived it.
                self.assertLess(coverage(lost["up"]), 90)
                self.assertGreater(sum(gap["ms"] for gap in tight["agent"]["gaps"]), 1000)
                self.assertGreaterEqual(coverage(late["up"]), 98)
                self.assertEqual(loose["agent"]["gaps"], [])
                self.assertGreater(late["up"][-10], lost["up"][-10] + 500)

    def test_lookahead_outlasts_a_short_downlink_blackout(self):
        def check(manifest, report, evidence):
            self.assertGreaterEqual(report["unsent_share"], 0.5)
            self.assertGreaterEqual(coverage(evidence["down"]), 98)
            heard = [value for value in evidence["down"] if value is not None]
            self.assertLess(max(heard) - min(heard), 50)
            self.assertEqual(manifest["playout"]["underruns"], 0)

        self.each("tts-blackout-500", check)

    def test_a_long_downlink_blackout_loses_no_speech(self):
        def check(manifest, report, evidence):
            lost, restored = report["raw"]["phase_evidence"]
            self.assertGreaterEqual(restored["requested_ms"] - lost["timestamp_ms"], 1900)
            self.assertGreaterEqual(report["unsent_share"], 0.5)
            # Only about 0.5 s of the lookahead is left for recovery, so the player may run dry.
            self.assertGreaterEqual(coverage(evidence["down"]), 98)

        self.each("tts-blackout-2000", check)

    def test_rebind_reconnects(self):
        def check(manifest, report, evidence):
            self.assertEqual(report["rebinds"], 1)
            hosts = [peer.rpartition(":")[0] for peer in manifest["agent"]["peer_history"]]
            self.assertEqual(sorted(set(hosts)), ["10.231.0.1", "10.231.0.3"])
            self.assertEqual({hop["local"].rpartition(":")[0] for hop in manifest["hop_history"]}, set(hosts))
            self.assertGreaterEqual(manifest["sessions"], 2)
            # The utterance has 1.5 s left when the address rotates, and its end gets through.
            self.assertGreater(coverage(evidence["up"][-30:]), 90)
            self.assertGreaterEqual(coverage(evidence["down"]), 98)
            # The speaker's clock stopped with the call and has to survive that.
            heard = [value for value in evidence["down"] if value is not None]
            self.assertTrue(0 < min(heard) <= max(heard) < 1000, (min(heard), max(heard)))

        self.each("nat-rebind", check)

    def test_cold_connect_pays_the_handshake(self):
        def check(manifest, _, evidence):
            # The QUIC handshake and the WebTransport request each wait a round trip.
            self.assertGreaterEqual(manifest["connect_ms"], 2 * scenario_policy("cold-connect-200")["rtt_ms"])
            # The caller was already talking. What outlived the budget by then is gone.
            first = next(i for i, value in enumerate(evidence["up"]) if value is not None)
            self.assertGreater(first * 10 + evidence["up"][first], manifest["connect_ms"])
            self.assertGreaterEqual(coverage(evidence["up"][first:]), 98)

        self.each("cold-connect-200", check)

    def test_echo_loop(self):
        def check(manifest, _, evidence):
            self.assertEqual(manifest["aec_mode"], "browser-baseline")
            # The room hears the reply when the caller does, and nothing cancels it.
            self.assertAlmostEqual(evidence["echo_ms"], 0, delta=10)
            self.assertAlmostEqual(evidence["interrupted_ms"], AEC["far_lead_ms"], delta=10)
            self.assertGreaterEqual(evidence["mic_margin_ms"], 0)

        self.each("aec", check)


if __name__ == "__main__":
    unittest.main()
