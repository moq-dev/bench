"""Drive both WebSocket rows across two real network namespaces."""

import unittest

from grader.voice import registry
TTS_LONG = "tts-blackout-1500-mid" if registry.SELECTED.number >= 4 else "tts-blackout-2000"


from adapters.voice_live import Live, StagedRebind
from runner.voice.matrix import VoiceCell

SCENARIOS = ("clean", "cold-connect-200", "blackout-1500-mid", TTS_LONG,
             *(("nat-rebind",) if registry.SELECTED.number < 4 else ()))


class WebSocket(Live):
    SLOT_POOL = "native"
    CELLS = tuple(VoiceCell(row, scenario) for row in ("ws-opus", "ws-pcm16") for scenario in SCENARIOS)
    # At 6x, half the reply is still unsent 833 ms after the blackout is due.
    REPLY_S = 16

    def test_clean(self):
        def check(folder, manifest, report):
            for way, capture in (("up", "uplink"), ("down", "downlink")):
                self.track(folder, capture)
                # TLS and TCP framing only add to the payload that crossed netem.
                self.assertGreater(report["raw"]["raw"][way]["qdisc"]["bytes"], manifest["encoded_bytes"][way])
            # Counters read before the reply drains would miss most of it.
            self.assertGreater(manifest["agent"]["tcp"]["bytes_sent"], manifest["encoded_bytes"]["down"])
            opus = manifest["negotiated_codec"] == "opus"
            for role in (manifest, manifest["agent"]):
                self.assertEqual(role["opus_mode"], "voip" if opus else None)
            self.assertEqual(manifest["sample_rate_hz"], 48_000 if opus else 24_000)
            self.assertAlmostEqual(manifest["payload_bitrate_bps"], 32_000 if opus else 384_000,
                                   delta=5_000 if opus else 0)
            self.assertEqual(manifest["tcp"]["tls"], "TLS 1.3")
            self.assertEqual(len(manifest["agent"]["peer_history"]), 1)

        self.each("clean", check)

    def test_cold_connect_pays_each_handshake(self):
        def check(folder, manifest, _):
            connection, = manifest["connections"]
            setup = [connection[key] for key in ("tcp_ms", "tls_ms", "upgrade_ms")]
            for step in setup:
                self.assertGreaterEqual(step, 200)
            # The caller was already talking, so the first word waits for all three.
            self.assertGreater(next(value for value in self.track(folder, "uplink") if value is not None), sum(setup))

        self.each("cold-connect-200", check)

    def test_blackout_stalls_the_utterance(self):
        def check(folder, manifest, report):
            lost, restored = report["raw"]["phase_evidence"]
            # TCP retransmits what the blackout dropped, so it arrives late.
            self.assertGreater(max(value for value in self.track(folder, "uplink") if value is not None),
                               restored["requested_ms"] - lost["timestamp_ms"])
            self.assertGreater(manifest["tcp"]["retransmits"], 0)

        self.each("blackout-1500-mid", check)

    def test_downlink_blackout_hits_the_reply(self):
        def check(folder, manifest, report):
            self.assertGreaterEqual(report["unsent_share"], 0.5)
            self.track(folder, "downlink")
            self.assertGreater(manifest["agent"]["tcp"]["retransmits"], 0)

        self.each(TTS_LONG, check)

    @unittest.skipIf(registry.SELECTED.number >= 4, "Epoch 4 covers nat-rebind in StagedRebind")
    def test_rebind_reconnects(self):
        def check(folder, manifest, _):
            self.assert_rebound(folder)
            self.assertEqual([item["local"] for item in manifest["connections"]], manifest["agent"]["peer_history"])
            self.assertEqual(len(manifest["connections"]), 2)
            # Speech resumes on the new connection and reaches the end of the turn.
            self.assertTrue(any(value is not None for value in self.track(folder, "uplink")[-50:]))

        self.each("nat-rebind", check)


class WebSocketStagedRebind(StagedRebind):
    SLOT_POOL = "native"
    CELLS = tuple(VoiceCell(row, "nat-rebind") for row in ("ws-opus", "ws-pcm16"))

    def test_tcp_stays_on_its_dead_connection(self):
        def check(manifest, backend):
            self.assertEqual((backend["rebinds"], backend["rebind_detected_ms"]), (0, None))
            self.assertEqual((len(manifest["connections"]), len(manifest["agent"]["peer_history"])), (1, 1))

        self.judge_each(False, check)


if __name__ == "__main__":
    unittest.main()
