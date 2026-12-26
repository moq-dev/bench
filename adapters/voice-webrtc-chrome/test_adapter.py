"""Exercise both rows offline through the real two-namespace runner boundary."""

import copy
import importlib.util
import json
import unittest
from pathlib import Path

import numpy as np

from adapters.voice_live import UTTERANCE_S, Live
from grader.audio import STEP, read_wav
from grader.voice.rir import VAD_RMS, window_power
from grader.voice.score import _clock
from runner.test_voice import judged
from runner.voice.matrix import AEC, AEC_KEYS, VoiceCell, min_latency_budget, scenario_policy

HERE = Path(__file__).resolve().parent
SPEC = importlib.util.spec_from_file_location("voice_chrome_manifest", HERE / "manifest.py")
manifest = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(manifest)
ENDPOINT = "10.231.0.2:5000"


def observation(tuned=True, **changes):
    codec = {"mimeType": "audio/opus", "clockRate": 48000, "sdpFmtpLine": "minptime=10;useinbandfec=1"}
    pair = {"local": "10.231.0.1:6000", "remote": ENDPOINT}
    return {
        "encoded_bytes": 9000, "received_bytes": 9000, "chromium": "1.2.3.4",
        "live": {"sent": {"targetBitrate": 32000},
                 "received": {"packetsReceived": 100, "packetsDiscarded": 90 if tuned else 0,
                              "jitterBufferTargetDelay": 750 if tuned else 40, "jitterBufferEmittedCount": 1000},
                 "codec": {"send": codec, "receive": codec}},
        "features": {"red": tuned, "inband_fec": True, "dred": False, "audio_nack": tuned, "opus_fmtp": {}},
        "pairs": [{"monotonic_ms": 1, "pair": pair}], "local": [pair["local"]],
        "applied": 750 if tuned else None, "buffer_wait_ms": [30, 60], "tts_handoff_ms": [1], "restarts": 0, "renegotiated": False,
        "signaling": [], "states": [], "trace": [], "clock_rtt_ms": 0.1, "settle_ms": 1000, "connect_ms": {}, **changes}


class Manifest(unittest.TestCase):
    def build(self, row="tuned", role="caller", **changes):
        result = copy.deepcopy(observation(row == "tuned", **changes))
        return manifest.build(f"webrtc-chrome-{row}", role, ENDPOINT, "veth-c", result)

    def test_rows_report_live_features(self):
        self.assertEqual(self.build()["sdp_features"], dict(red=True, inband_fec=True, dred=False, audio_nack=True))
        self.assertFalse(self.build("default")["sdp_features"]["red"])

    def test_tuned_without_live_redundancy_is_void(self):
        # Negotiated RED that never reaches the wire is a silent fallback.
        result = observation()
        result["live"]["received"]["packetsDiscarded"] = 0
        with self.assertRaisesRegex(ValueError, "did not send RED"):
            self.build(live=result["live"])
        with self.assertRaisesRegex(ValueError, "did not send RED"):
            self.build(features={**result["features"], "inband_fec": False})
        live = observation()["live"]
        live["codec"]["receive"] = {**live["codec"]["receive"], "sdpFmtpLine": "minptime=10"}
        with self.assertRaisesRegex(ValueError, "did not send RED"):
            self.build(live=live)

    def test_redundancy_is_judged_before_an_address_change(self):
        def pair(at, local="10.231.0.1:6000", remote=ENDPOINT):
            return {"monotonic_ms": at, "pair": {"local": local, "remote": remote}}

        def point(at, received, discarded):
            return {"monotonic_ms": at, "received": {"packetsReceived": received, "packetsDiscarded": discarded}}

        # Padding after the move drags the whole call below half.
        padded = observation()["live"]
        padded["received"].update(packetsReceived=300, packetsDiscarded=120)
        moves = {"local": pair(500, local="10.231.0.3:6000"), "remote": pair(500, remote="10.231.0.2:5001")}
        trace = [{"monotonic_ms": 100}, point(200, 50, 45), point(400, 100, 90), point(500.1, 300, 120)]
        for name, move in moves.items():
            with self.subTest(name):
                self.assertTrue(self.build(live=padded, pairs=[pair(1), move], trace=trace)["sdp_features"]["red"])
                # Neither copies that only follow the move nor an empty window prove RED.
                for early in ([point(400, 100, 0)], [point(400, 0, 0)], [{"monotonic_ms": 400}], []):
                    with self.assertRaisesRegex(ValueError, "did not send RED"):
                        self.build(pairs=[pair(1), move], trace=[*early, point(500.1, 1000, 900)])
        with self.assertRaisesRegex(ValueError, "did not send RED"):
            self.build(live=padded, trace=trace)

        # The agent learns the caller's withheld address without anyone moving.
        agent = dict(role="agent", local=[ENDPOINT])
        caller = "10.231.0.1:6000"
        known = [pair(1, ENDPOINT, None), pair(150, ENDPOINT, caller)]
        self.assertTrue(self.build(pairs=known, trace=[point(100, 10, 0)], **agent)["sdp_features"]["red"])
        with self.assertRaisesRegex(ValueError, "did not send RED"):
            self.build(live=padded, pairs=known, trace=trace, **agent)
        known += [pair(300, ENDPOINT, None), pair(500, ENDPOINT, "10.231.0.3:6000")]
        self.assertTrue(self.build(live=padded, pairs=known, trace=trace, **agent)["sdp_features"]["red"])

    def test_latency_is_what_the_receiver_did(self):
        self.assertIsNone(self.build()["max_latency_ms"])
        self.assertEqual(self.build()["min_latency_ms"], 750)
        self.assertIsNone(self.build("default")["max_latency_ms"])
        self.assertIsNone(self.build("default")["min_latency_ms"])
        # Applied floor comes from receiver.jitterBufferTarget; adaptive target stays separate.
        live = observation()["live"]
        live["received"]["jitterBufferTargetDelay"] = 820
        built = self.build(live=live, applied=750)
        self.assertEqual(built["min_latency_ms"], 750)
        self.assertAlmostEqual(built["jitter_buffer_target_delay_ms"], 820)
        self.assertIsNone(self.build(applied=None)["min_latency_ms"])

    def test_route_must_match(self):
        stray = [{"pair": {"local": "10.231.0.1:6000", "remote": "10.231.0.2:1"}}]
        with self.assertRaisesRegex(ValueError, "instead of"):
            self.build(pairs=stray)
        with self.assertRaisesRegex(ValueError, "announced socket"):
            self.build(role="agent", local=["10.231.0.2:7"])

    def test_codec_and_microphone_modes(self):
        result = observation()
        result["live"]["codec"]["send"]["mimeType"] = "audio/PCMU"
        with self.assertRaisesRegex(ValueError, "unexpected live codec"):
            self.build(live=result["live"])
        self.assertEqual(self.build()["aec_mode"], "none")
        self.assertEqual(self.build(settings={"echoCancellation": True, "autoGainControl": False})["aec_mode"],
                         "libwebrtc-aec3 echoCancellation")
        self.assertEqual(self.build(settings={"noiseSuppression": True})["aec_mode"], "off")


class Chrome(Live):
    """Real Chromium pairs."""

    CELLS = CLEAN, STOCK, REBIND, ROOM = (
        VoiceCell("webrtc-chrome-default", "clean"), VoiceCell("webrtc-chrome-default", "cold-connect-80"),
        VoiceCell("webrtc-chrome-tuned", "nat-rebind"), VoiceCell("webrtc-chrome-tuned", "aec"))

    @judged
    def test_impairments_share_a_blind_normal_call(self):
        folders = self.run_cells(self.REBIND.adapter, "blackout-1500-mid")
        folders[self.REBIND.profile], _ = self.result(self.REBIND)
        for profile, folder in folders.items():
            with self.subTest(profile=profile):
                self.track(folder, "downlink")
            for role in ("agent", "caller"):
                config = json.loads((folder / "control" / f"{role}.config.json").read_text())
                self.assertEqual(config["call_mode"], "normal")
                self.assertIsNone(config.get("aec_params"))
                self.assertFalse({"scenario", "scenario_kind"} & config.keys())
                self.assertFalse({"scenario", "scenario_kind"} & config["metadata"].keys())
            metadata = json.loads((folder / "metadata.json").read_text())
            self.assertEqual(metadata["scenario"], profile)
            self.assertEqual(metadata["scenario_kind"], scenario_policy(profile)["kind"])

    def result(self, cell):
        folder = self.folders[cell]
        self.calls.append(folder)
        return folder, self.manifest(folder)

    @judged
    def test_stock_row_crosses_the_impaired_link(self):
        folder, data = self.result(self.STOCK)
        self.assertEqual(data["sdp_features"], dict(red=False, inband_fec=True, dred=False, audio_nack=False))
        self.assertIsNone(data["jitter_buffer_target_ms"])
        self.assertEqual(data["presentation"], {"audio_output_ms": 30})
        # The offer and answer each count, even if HTTP reuses the connection.
        self.assert_p2p_signaling(self.result(self.CLEAN)[1], "10.231.0.1", "10.231.0.1")
        self.assert_p2p_signaling(data, "10.231.0.1", "10.231.0.1")
        # TCP setup and fetching the offer precede ICE and DTLS.
        self.assertGreaterEqual(data["connect_ms"]["ice"], 3 * 80)
        self.assertGreaterEqual(data["connect_ms"]["connected"], 4 * 80)
        for capture in ("uplink", "downlink"):
            # Nothing can arrive before its 40 ms propagation delay.
            self.assertGreater(min(value for value in self.track(folder, capture) if value is not None), 40)
        # The caller talks while dialing, and ICE alone costs it a round trip of speech.
        self.assertEqual(self.track(folder, "uplink")[:8], [None] * 8)

    @judged
    def test_tuned_row_restarts_ice_after_a_rebind(self):
        _, data = self.result(self.REBIND)
        self.assertTrue(data["sdp_features"]["red"] and data["sdp_features"]["inband_fec"])
        self.assertEqual((data["ice_restarts"], data["agent"]["ice_restarts"]), (1, 1))
        self.assert_p2p_signaling(data, "10.231.0.1", "10.231.0.1", "10.231.0.3")
        self.assertFalse(data["renegotiated"])
        hosts = [peer.split(":")[0] for peer in data["agent"]["peer_history"]]
        self.assertEqual((hosts[0], hosts[-1]), ("10.231.0.1", "10.231.0.3"))
        last = data["hop_history"][-1]["pair"]
        self.assertTrue(last["local"].startswith("10.231.0.3:") and last["remote"].startswith("10.231.0.2:"))

    @judged
    def test_room_feeds_the_live_canceller(self):
        folder, data = self.result(self.ROOM)
        self.assertEqual(data["aec_mode"], "libwebrtc-aec3 echoCancellation")
        self.assertEqual(data["agent"]["aec_mode"], "none")
        self.assertGreater(data["room"]["gain"], 0)
        self.assertEqual(data["presentation"], {"device": "room"})
        self.track(folder, "downlink")
        metadata = json.loads((folder / "metadata.json").read_text())
        self.assertIs(metadata["render_tap"], True)
        self.assertEqual({key: metadata[key] for key in AEC_KEYS}, {key: AEC[key] for key in AEC_KEYS})
        # The caller interrupts the rendered reply by the locked lead, and the call outlasts both turns.
        render = read_wav(folder / "downlink.wav")
        clock, _ = _clock(folder / "downlink_timestamps.json", len(render))
        origins = [json.loads((folder / name).read_text())["origin_ms"] for name in ("downlink_timestamps.json", "timestamps.json")]
        onset = clock[np.flatnonzero(window_power(render) >= VAD_RMS**2)[0] * STEP] + origins[0]
        self.assertAlmostEqual(origins[1] - onset, AEC["far_lead_ms"], delta=11)
        microphone, _ = _clock(folder / "timestamps.json", len(read_wav(folder / "audio.wav")))
        render_end = onset + self.REPLY_S * 1000 - origins[1]
        spoken = max(render_end, UTTERANCE_S * 1000)
        # Both turns, their transit and the room's reverberation fit with margin.
        self.assertGreater(microphone[-1] - min_latency_budget(scenario_policy("aec")), spoken + 500)


if __name__ == "__main__":
    unittest.main()
