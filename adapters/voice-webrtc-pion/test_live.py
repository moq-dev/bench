"""Run the Pion caller and agent across two real network namespaces."""

import subprocess
import unittest

from grader.voice import registry
TTS_LONG = "tts-blackout-1500-mid" if registry.SELECTED.number >= 4 else "tts-blackout-1500-mid"


from adapters.voice_live import Live, StagedRebind
from runner.test_voice import judged
from runner.voice.matrix import VoiceCell


class Pion(Live):
    SLOT_POOL = "native"

    @judged
    def test_clean_cold_and_rebind(self):
        cells = self.run_cells("webrtc-pion-p2p", "clean", "nat-rebind", "cold-connect-200", TTS_LONG)
        for way in ("uplink", "downlink"):
            self.track(cells["clean"], way)
        manifest = self.manifest(cells["clean"])
        self.assertEqual(manifest["sdp_features"], {"red": False, "inband_fec": False, "dred": False, "audio_nack": False})
        self.assertEqual(manifest["ice_restarts"], 0)
        for endpoint in (manifest, manifest["agent"]):
            self.assertIsNone(endpoint["max_latency_ms"])
        self.assert_p2p_signaling(manifest, "10.231.0.1")
        self.assert_p2p_signaling(self.manifest(cells["cold-connect-200"]), "10.231.0.1")
        self.assert_p2p_signaling(self.manifest(cells["nat-rebind"]), "10.231.0.1", "10.231.0.3")
        # The runner adds the caller's speaker.
        self.assertNotIn("presentation", manifest)
        self.assert_cold(cells["cold-connect-200"], 200)
        self.assert_rebound(cells["nat-rebind"])
        self.assertGreaterEqual(self.manifest(cells["nat-rebind"])["ice_restarts"], 1)

    @judged
    def test_aec_is_rejected(self):
        with self.assertRaises(subprocess.CalledProcessError):
            self.run_cells("webrtc-pion-p2p", "aec")


class PionStagedRebind(StagedRebind):
    SLOT_POOL = "native"
    CELLS = VoiceCell("webrtc-pion-p2p", "nat-rebind"),

    def test_a_disconnect_restarts_ice(self):
        def check(manifest, backend):
            self.assertGreaterEqual(manifest["ice_restarts"], 1)
            self.assertIsNotNone(backend["rebind_detected_ms"])

        self.judge_each(True, check)


class PionStagedRebindGivesUp(PionStagedRebind):
    RECOVERY_MS = 1

    def test_a_disconnect_restarts_ice(self):
        self.judge_each(False, lambda manifest, backend: self.assertEqual((backend["rebinds"], manifest["ice_restarts"]), (0, 0)))


if __name__ == "__main__":
    unittest.main()
