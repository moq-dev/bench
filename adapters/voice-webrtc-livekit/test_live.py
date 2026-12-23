"""Run two Chromium pages and the SFU across two real network namespaces."""

import unittest

from adapters.voice_live import Live


class LiveKit(Live):
    def test_clean_rebind_and_aec(self):
        cells = self.run_cells("webrtc-livekit-sfu", "clean", "nat-rebind", "aec")
        for way in ("uplink", "downlink"):
            # NetEq may stretch a few steps while it settles.
            self.assertGreaterEqual(self.coverage(cells["clean"], way), 95)
        manifest = self.manifest(cells["clean"])
        self.assertEqual(manifest["aec_mode"], "none")
        self.assertEqual(manifest["reconnects"], 0)
        self.assertTrue(manifest["sdp_features"]["audio_nack"])
        self.assert_rebound(cells["nat-rebind"])
        self.assertGreaterEqual(self.manifest(cells["nat-rebind"])["reconnects"], 1)
        self.assertEqual(self.manifest(cells["aec"])["aec_mode"], "browser-default")
        # A torn speaker tap would feed the canceller an echo it never played.
        self.assertGreaterEqual(self.coverage(cells["aec"], "downlink"), 95)


if __name__ == "__main__":
    unittest.main()
