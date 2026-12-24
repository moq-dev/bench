"""Drive both WebSocket rows through the production runner, namespaces and netem, without ASR or a corpus."""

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

ROWS = ("ws-opus", "ws-pcm16")
SCENARIOS = ("clean", "cold-connect-200", "blackout-1500-early", "tts-blackout-2000", "nat-rebind")


def stamp(_, source):
    """Write band-limited noise, which every codec keeps and no two spans share."""
    source.mkdir()
    # The utterance must outlast the 5 s address rotation, and the reply the loss as long as the pinned one does.
    for seed, (key, seconds) in enumerate((("uplink_asset_id", 6), ("downlink_asset_id", 8))):
        noise = np.random.default_rng(seed).normal(0, 3000, seconds * RATE)
        write_wav(source / f"{POLICY[key]}.wav", np.clip(np.convolve(noise, np.ones(12) / 4, "same"), -32000, 32000))


def latencies(source, work, key, capture, timestamps):
    """Return each matched 10 ms interval's latency, or None where it was lost."""
    reference, played = read_wav(source / f"{POLICY[key]}.wav"), read_wav(work / capture)
    clock, _ = _clock(work / timestamps, len(played))
    matches = locate(reference, played, clock)
    return [clock[matches[i]] - i / 48 if i in matches else None for i in range(0, len(reference), STEP)]


def grade(source, work, destination):
    destination.mkdir(parents=True)
    report = {**good_report(), "scenario": json.loads((work / "metadata.json").read_text())["scenario"]}
    (destination / "report.json").write_text(json.dumps(report))
    (destination / "latency.json").write_text(json.dumps({
        "up": latencies(source, work, "uplink_asset_id", "audio.wav", "timestamps.json"),
        "down": latencies(source, work, "downlink_asset_id", "downlink.wav", "downlink_timestamps.json"),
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
        run.subprocess.run([run.executable(ROWS[0]), "-h"], check=True, capture_output=True)
        with ThreadPoolExecutor(len(cells)) as pool:
            list(pool.map(run_cell, cells))

    def each(self, scenario, check):
        for row in ROWS:
            folder = self.root / row / scenario / VoiceCell(row, scenario).path / "1"
            with self.subTest(row=row), blame_host([folder]):
                check(*(json.loads((folder / name).read_text())
                        for name in ("adapter.json", "impairment.report.json", "latency.json")))

    def coverage(self, latency):
        return 100 * sum(value is not None for value in latency) / len(latency)

    def test_clean(self):
        def check(manifest, report, latency):
            # The policy's own Clean floor.
            for way in ("up", "down"):
                self.assertGreaterEqual(self.coverage(latency[way]), POLICY["min_speech_coverage_pct"])
                # TLS and TCP framing only add to the payload that crossed netem.
                self.assertGreater(report["raw"]["raw"][way]["qdisc"]["bytes"], manifest["encoded_bytes"][way])
            # Counters read before the reply drains would miss most of it.
            self.assertGreater(manifest["agent"]["tcp"]["bytes_sent"], manifest["encoded_bytes"]["down"])
            opus = manifest["negotiated_codec"] == "opus"
            self.assertEqual(manifest["sample_rate_hz"], 48_000 if opus else 24_000)
            self.assertAlmostEqual(manifest["payload_bitrate_bps"], 32_000 if opus else 384_000,
                                   delta=5_000 if opus else 0)
            self.assertEqual(manifest["tcp"]["tls"], "TLS 1.3")
            self.assertEqual(len(manifest["agent"]["peer_history"]), 1)

        self.each("clean", check)

    def test_cold_connect_pays_each_handshake(self):
        def check(manifest, _, latency):
            connection, = manifest["connections"]
            setup = [connection[key] for key in ("tcp_ms", "tls_ms", "upgrade_ms")]
            for step in setup:
                self.assertGreaterEqual(step, 200)
            # The caller was already talking, so the first word waits for all three.
            self.assertGreater(next(value for value in latency["up"] if value is not None), sum(setup))

        self.each("cold-connect-200", check)

    def test_blackout_stalls_without_loss(self):
        def check(manifest, report, latency):
            lost, restored = report["raw"]["phase_evidence"]
            up = latency["up"]
            # TCP retransmits everything, so the audio survives but arrives late.
            self.assertGreaterEqual(self.coverage(up), 95)
            self.assertGreater(max(value for value in up if value is not None),
                               restored["requested_ms"] - lost["timestamp_ms"])
            self.assertGreater(manifest["tcp"]["retransmits"], 0)

        self.each("blackout-1500-early", check)

    def test_downlink_blackout_hits_the_reply(self):
        def check(manifest, report, latency):
            self.assertGreaterEqual(report["unsent_share"], 0.5)
            self.assertGreaterEqual(self.coverage(latency["down"]), 95)
            self.assertGreater(manifest["agent"]["tcp"]["retransmits"], 0)

        self.each("tts-blackout-2000", check)

    def test_rebind_reconnects(self):
        def check(manifest, report, latency):
            self.assertEqual(report["rebinds"], 1)
            first, second = manifest["agent"]["peer_history"]
            self.assertTrue(first.startswith("10.231.0.1:") and second.startswith("10.231.0.3:"))
            self.assertEqual([item["local"] for item in manifest["connections"]], [first, second])
            self.assertEqual(manifest["hop"]["local"], second)
            # Speech resumes on the new connection and reaches the end of the turn.
            self.assertGreater(self.coverage(latency["up"][-50:]), 95)

        self.each("nat-rebind", check)


if __name__ == "__main__":
    unittest.main()
