"""Run two Chromium pages and the SFU across two real network namespaces."""

import json
import unittest

from grader.voice import registry
TTS_LONG = "tts-blackout-1500-mid" if registry.SELECTED.number >= 4 else "tts-blackout-2000"


import numpy as np

from adapters.voice_live import ROOM, Live, StagedRebind
from grader.audio import read_wav
from grader.voice.rir import VAD_RMS, window_power
from grader.voice.clock import _clock
from runner.test_voice import judged
from runner.voice.matrix import AEC, AEC_KEYS, VoiceCell


class LiveKit(Live):
    @judged
    def test_clean_cold_and_rebind(self):
        profiles = ("clean", "cold-connect-200", TTS_LONG)
        if registry.SELECTED.number < 4:
            profiles = ("clean", "nat-rebind", "cold-connect-200", TTS_LONG)
        cells = self.run_cells("webrtc-livekit-sfu", *profiles)
        for way in ("uplink", "downlink"):
            self.track(cells["clean"], way)
        manifest = self.manifest(cells["clean"])
        self.assert_processes(cells["clean"])
        self.assertEqual(manifest["aec_mode"], "none")
        self.assertEqual(manifest["reconnects"], 0)
        self.assertIsNone(manifest["max_latency_ms"])
        self.assertEqual(manifest["presentation"], {"audio_output_ms": 30})
        self.assertNotIn("presentation", manifest["agent"])
        self.assertEqual(manifest["bitrate_bps"], 32_000)
        self.assertTrue(manifest["sdp_features"]["audio_nack"])
        self.assert_cold(cells["cold-connect-200"], 200)
        for profile in profiles:
            sockets = self.manifest(cells[profile])["signaling"]
            self.assertEqual({(s["local"], s["remote"]) for s in sockets}, {(None, "10.231.0.2:7880")})
            if profile == "nat-rebind":
                phase, = json.loads((cells[profile] / "backend.json").read_text())["phase_evidence"]
                self.assertLess(sockets[0]["monotonic_ms"], phase["rebound_ms"])
                self.assertGreaterEqual(sockets[-1]["monotonic_ms"], phase["rebound_ms"])
            else:
                self.assertEqual(len(sockets), 1)
        if "nat-rebind" in cells:
            self.assert_rebound(cells["nat-rebind"])
            self.assertGreaterEqual(self.manifest(cells["nat-rebind"])["reconnects"], 1)

    @judged
    def test_aec(self):
        # The sound card runs in real time, so nothing else shares this run.
        folder = self.run_cells("webrtc-livekit-sfu", "aec")["aec"]
        manifest = self.manifest(folder)
        self.assertEqual(manifest["aec_mode"], "browser-default")
        settings = manifest["capture_settings"]
        self.assertIsInstance(settings, dict)
        self.assertTrue({"echoCancellation", "noiseSuppression", "autoGainControl", "voiceIsolation", "sampleRate", "channelCount"} <= settings.keys())
        self.assertEqual(manifest["presentation"], {"device": "room"})
        self.track(folder, "downlink")
        self.assert_interrupted(folder)

    def assert_interrupted(self, folder):
        """The caller talks over the reply on time, and the microphone outlasts the echo."""
        metadata = json.loads((folder / "metadata.json").read_text())
        self.assertEqual({key: metadata[key] for key in AEC_KEYS}, {key: AEC[key] for key in AEC_KEYS})
        speaker = read_wav(folder / "downlink.wav")
        played, reply_ms = _clock(folder / "downlink_timestamps.json", len(speaker))
        heard, origin_ms = _clock(folder / "timestamps.json", len(read_wav(folder / "audio.wav")))
        onset = np.flatnonzero(window_power(speaker) >= VAD_RMS**2)[0] * 480
        self.assertAlmostEqual(origin_ms - reply_ms - played[onset], AEC["far_lead_ms"], delta=1)
        room_ms = AEC["acoustic_delay_ms"] + len(read_wav(folder / "source" / ROOM)) / 48
        self.assertLess(heard[0], 10)
        self.assertGreater(origin_ms + heard[-1], reply_ms + played[-1] + room_ms)


class LiveKitStagedRebind(StagedRebind):
    CELLS = VoiceCell("webrtc-livekit-sfu", "nat-rebind"),

    def test_the_sdk_notices_too_late(self):
        # Left alone, it resumes its session 15 s after the change, as the Epoch 3 test above waits for.
        self.judge_each(False, lambda manifest, backend: self.assertEqual(
            (backend["rebinds"], backend["rebind_detected_ms"], manifest["reconnects"]), (0, None, 0)))


if __name__ == "__main__":
    unittest.main()
