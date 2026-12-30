"""Drive both MoQ JS rows across two real network namespaces."""

import json
import unittest

import numpy as np

from adapters.voice_live import ROOM, Live
from grader.audio import read_wav
from grader.stamp import VOICE_ROLES
from grader.voice import registry
from grader.voice.rir import VAD_RMS, convolve_rir, window_power
from grader.voice.clock import _clock
from runner.test_voice import blame_host
from runner.voice.matrix import AEC, POLICY, VoiceCell, scenario_policy, voice_profiles

ROWS = ("moq-js-direct", "moq-js-relay")
_SWEEP = tuple(name for name in voice_profiles() if name.startswith("blackout-1500-mid-max-"))
_SHORT_TTS = "tts-blackout-500-mid" if registry.SELECTED.number >= 4 else "tts-blackout-500"
_LONG_TTS = next(name for name in voice_profiles()
                 if name.startswith("tts-blackout-") and scenario_policy(name)["blackout_ms"] > 500)
SCENARIOS = ("clean", *_SWEEP, _SHORT_TTS, _LONG_TTS, "nat-rebind", "cold-connect-200")


def offset(signal, reference):
    """Return where the reference best matches inside the signal, in milliseconds."""
    size = 1 << (len(signal) + len(reference)).bit_length()
    peak = int(np.fft.irfft(np.fft.rfft(signal, size) * np.conj(np.fft.rfft(reference, size)), size).argmax())
    return (peak if peak < size // 2 else peak - size) / 48


class MoqJsLive(Live):
    # Eight calls peaked at 4.57 GiB cgroup RSS on x64, while four calls peaked at 2.73 GiB.
    MAX_CAPTURE_CONCURRENCY = 4
    # At 6x, synthesis reaches halfway 458 ms after loss is due and leads playout by <10 s.
    REPLY_S = 11.5
    # The agent is a Bun process.
    RUNTIMES = ("bun",)


class MoqJs(MoqJsLive):
    CELLS = tuple(VoiceCell(row, scenario) for row in ROWS for scenario in SCENARIOS
                  if (row, scenario) != ("moq-js-relay", _SHORT_TTS))

    def test_clean(self):
        def check(folder, manifest, report):
            self.assert_processes(folder)
            for way, capture in (("up", "uplink"), ("down", "downlink")):
                self.track(folder, capture)
                # QUIC framing only adds to the payload that crossed netem.
                self.assertGreater(report["raw"]["raw"][way]["qdisc"]["bytes"], manifest["encoded_bytes"][way])
            self.assertEqual(manifest["dials"], [True])
            self.assertEqual(len(manifest["agent"]["peer_history"]), 1)
            # Even the longer burst (1.92 s at 6x) arrives within the original 4 s.
            self.assertLess(manifest["agent"]["reply"]["delivered_ms"], 4000)
            self.assertEqual("agent.moq-relay" in manifest["versions"], manifest["adapter"] == "moq-js-relay")

        self.each("clean", check)

    def test_max_latency_reaches_the_agent(self):
        for row in ROWS:
            profiles = [name for name in SCENARIOS if name.startswith("blackout-1500-mid-max-")]
            folders = [self.folders[VoiceCell(row, name)] for name in profiles]
            with self.subTest(row=row), blame_host(folders):
                tight, loose = map(self.manifest, folders)
                budgets = [scenario_policy(name)["max_latency_ms"] for name in profiles]
                self.assertEqual([tight["agent"]["max_latency_ms"], loose["agent"]["max_latency_ms"]], budgets)
                for folder in folders:
                    self.track(folder, "uplink")
                # A blackout longer than the budget costs the speech that outlived it.
                self.assertGreater(sum(gap["ms"] for gap in tight["agent"]["gaps"]), 1000)

    def test_a_short_downlink_blackout_hits_the_reply(self):
        def check(folder, _, report):
            self.assertGreaterEqual(report["unsent_share"], 0.5)
            self.track(folder, "downlink")

        self.each(_SHORT_TTS, check)

    def test_a_long_downlink_blackout_hits_the_reply(self):
        profile = _LONG_TTS
        def check(folder, _, report):
            lost, restored = report["raw"]["phase_evidence"]
            self.assertGreaterEqual(restored["requested_ms"] - lost["timestamp_ms"], scenario_policy(profile)["blackout_ms"] - 100)
            self.assertGreaterEqual(report["unsent_share"], 0.5)
            self.track(folder, "downlink")

        self.each(profile, check)

    def test_rebind_reconnects(self):
        def check(folder, manifest, report):
            self.assertEqual(report["rebinds"], 1)
            hosts = [peer.rpartition(":")[0] for peer in manifest["agent"]["peer_history"]]
            self.assertEqual(sorted(set(hosts)), ["10.231.0.1", "10.231.0.3"])
            self.assertEqual({hop["local"].rpartition(":")[0] for hop in manifest["hop_history"]}, set(hosts))
            self.assertGreaterEqual(manifest["sessions"], 2)
            # The utterance has 1.5 s left when the address rotates, and its end gets through.
            self.assertTrue(any(value is not None for value in self.track(folder, "uplink")[-30:]))
            # The speaker's clock stopped with the call and has to survive that.
            self.track(folder, "downlink")

        self.each("nat-rebind", check)

    def test_cold_connect_pays_the_handshake(self):
        def check(folder, manifest, _):
            # The QUIC handshake and the WebTransport request each wait a round trip.
            self.assertGreaterEqual(manifest["connect_ms"], 2 * scenario_policy("cold-connect-200")["rtt_ms"])
            # The caller was already talking. What outlived the budget by then is gone.
            first, latency = next((i, value) for i, value in enumerate(self.track(folder, "uplink")) if value is not None)
            self.assertGreater(first * 10 + latency, manifest["connect_ms"])

        self.each("cold-connect-200", check)


class Echo(MoqJsLive):
    # The staged gate runs just these two cells, independently of the active epoch's other scenarios.
    CELLS = tuple(VoiceCell(row, "aec") for row in ROWS)

    def test_echo_loop(self):
        def check(folder, manifest, _):
            expected_mode = "off" if registry.SELECTED.number >= 4 else "browser-baseline"
            self.assertEqual(manifest["aec_mode"], expected_mode)
            if registry.SELECTED.number >= 4:
                settings = manifest["capture_settings"]
                self.assertIsInstance(settings, dict)
                self.assertFalse(settings["echoCancellation"])
                self.assertFalse(settings["noiseSuppression"])
                self.assertFalse(settings["autoGainControl"])
                self.assertIn("voiceIsolation", settings)
                # Chromium's uncancelled PulseAudio track exposes its native 44.1 kHz stereo
                # stream here. Publish.Audio.Capture downmixes and resamples it at the shared
                # Voice boundary, so retain the runtime values instead of claiming the room's
                # pipe format was negotiated by getUserMedia.
                self.assertIn(settings["sampleRate"], (44100, 48000))
                self.assertIn(settings["channelCount"], (1, 2))
            microphone, near, speaker = (read_wav(path).astype(float) for path in (
                folder / "audio.wav", folder / "source" / VOICE_ROLES[POLICY["uplink_asset_id"]][1], folder / "downlink.wav"))
            rir = read_wav(folder / "source" / ROOM)
            events = {event["event"]: event["monotonic_ms"]
                      for event in map(json.loads, (folder / "caller/caller.events.jsonl").read_text().splitlines())}
            spoke_at = events["utterance_started"]
            played, reply_ms = _clock(folder / "downlink_timestamps.json", len(speaker))
            onset = np.flatnonzero(window_power(speaker) >= VAD_RMS**2)[0] * 480
            last_audible = np.flatnonzero(window_power(speaker) >= VAD_RMS**2)[-1] * 480
            self.assertAlmostEqual(spoke_at - reply_ms - played[onset], AEC["far_lead_ms"], delta=10)
            # The room hears the reply when the caller does, and nothing cancels it.
            # Use what the speaker played, because the player may stretch the reply onto a new delay.
            _, origin = _clock(folder / "downlink_timestamps.json", len(speaker))
            echo = offset(microphone, convolve_rir(speaker, rir, AEC["acoustic_delay_ms"]))
            self.assertAlmostEqual(spoke_at - offset(microphone, near) + echo, origin + played[0], delta=10)
            # Every recorded reflection has to reach the microphone before it closes.
            heard = self.agent_clock(folder).heard
            room_ms = AEC["acoustic_delay_ms"] + len(rir) / 48
            self.assertGreaterEqual(spoke_at + heard[-1], origin + played[last_audible] + room_ms)

        self.each("aec", check)


if __name__ == "__main__":
    unittest.main()
