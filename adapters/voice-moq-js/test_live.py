"""Drive both MoQ JS rows across two real network namespaces."""

import json
import tomllib
import unittest

import numpy as np
import tomli_w

from adapters.voice_live import ROOM, Live, StagedRebind
from grader.audio import read_wav
from grader.stamp import VOICE_ROLES
from grader.voice.rir import convolve_rir
from grader.voice.clock import _clock
from runner.test_voice import blame_host
from runner.voice.matrix import AEC, POLICY, VoiceCell, scenario_policy

ROWS = ("moq-js-direct", "moq-js-relay")
SCENARIOS = ("clean", "blackout-1500-mid-max-150", "blackout-1500-mid-max-3000", "tts-blackout-500", "tts-blackout-2000", "nat-rebind", "cold-connect-200", "aec")


def offset(signal, reference):
    """Return where the reference best matches inside the signal, in milliseconds."""
    size = 1 << (len(signal) + len(reference)).bit_length()
    peak = int(np.fft.irfft(np.fft.rfft(signal, size) * np.conj(np.fft.rfft(reference, size)), size).argmax())
    return (peak if peak < size // 2 else peak - size) / 48


class MoqJs(Live):
    # Eight calls peaked at 4.57 GiB cgroup RSS on x64, while four calls peaked at 2.73 GiB.
    MAX_CAPTURE_CONCURRENCY = 4
    CELLS = tuple(VoiceCell(row, scenario) for row in ROWS for scenario in SCENARIOS
                  if (row, scenario) != ("moq-js-relay", "tts-blackout-500"))
    # At 6x, synthesis reaches halfway 458 ms after loss is due and leads playout by <10 s.
    REPLY_S = 11.5
    # The agent is a Bun process.
    RUNTIMES = ("bun",)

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
            folders = [self.folders[VoiceCell(row, f"blackout-1500-mid-max-{budget}")] for budget in (150, 3000)]
            with self.subTest(row=row), blame_host(folders):
                tight, loose = map(self.manifest, folders)
                self.assertEqual([tight["agent"]["max_latency_ms"], loose["agent"]["max_latency_ms"]], [150, 3000])
                for folder in folders:
                    self.track(folder, "uplink")
                # A blackout longer than the budget costs the speech that outlived it.
                self.assertGreater(sum(gap["ms"] for gap in tight["agent"]["gaps"]), 1000)

    def test_a_short_downlink_blackout_hits_the_reply(self):
        def check(folder, _, report):
            self.assertGreaterEqual(report["unsent_share"], 0.5)
            self.track(folder, "downlink")

        self.each("tts-blackout-500", check)

    def test_a_long_downlink_blackout_hits_the_reply(self):
        def check(folder, _, report):
            lost, restored = report["raw"]["phase_evidence"]
            self.assertGreaterEqual(restored["requested_ms"] - lost["timestamp_ms"], 1900)
            self.assertGreaterEqual(report["unsent_share"], 0.5)
            self.track(folder, "downlink")

        self.each("tts-blackout-2000", check)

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

    def test_echo_loop(self):
        def check(folder, manifest, _):
            self.assertEqual(manifest["aec_mode"], "browser-baseline")
            microphone, near, speaker = (read_wav(path).astype(float) for path in (
                folder / "audio.wav", folder / "source" / VOICE_ROLES[POLICY["uplink_asset_id"]][1], folder / "downlink.wav"))
            rir = read_wav(folder / "source" / ROOM)
            events = {event["event"]: event["monotonic_ms"]
                      for event in map(json.loads, (folder / "caller/caller.events.jsonl").read_text().splitlines())}
            spoke_at = events["utterance_started"]
            self.assertAlmostEqual(spoke_at - events["first_playout"], AEC["far_lead_ms"], delta=10)
            # The room hears the reply when the caller does, and nothing cancels it.
            # Use what the speaker played, because the player may stretch the reply onto a new delay.
            played, origin = _clock(folder / "downlink_timestamps.json", len(speaker))
            echo = offset(microphone, convolve_rir(speaker, rir, AEC["acoustic_delay_ms"]))
            self.assertAlmostEqual(spoke_at - offset(microphone, near) + echo, origin + played[0], delta=10)
            # Every recorded reflection has to reach the microphone before it closes.
            heard, _ = _clock(folder / "timestamps.json", len(microphone))
            room_ms = AEC["acoustic_delay_ms"] + len(rir) / 48
            self.assertGreaterEqual(spoke_at + heard[-1], origin + played[-1] + room_ms)

        self.each("aec", check)


class MoqJsStagedRebind(StagedRebind):
    CELLS = tuple(VoiceCell(row, "nat-rebind") for row in ROWS)
    RUNTIMES = ("bun",)

    def test_the_library_reconnects(self):
        def check(manifest, backend):
            self.assertGreaterEqual(manifest["sessions"], 2)
            self.assertIsNotNone(backend["rebind_detected_ms"])

        self.judge_each(True, check)


class MoqJsStagedRebindGivesUp(MoqJsStagedRebind):
    """The library reconnects, but the caller hangs up before the reply can cross the link."""

    # Allow the ~1.5 s reconnect after rotation at 5 s before testing an immediate hang-up.
    SPEAK_S = 8
    RECOVERY_MS = 1

    def test_the_library_reconnects(self):
        def check(manifest, backend):
            # Reaching the agent from the new address is not enough, and what was noticed still counts.
            self.assertGreaterEqual(backend["rebinds"], 1)
            self.assertIsNotNone(backend["rebind_detected_ms"])
            self.assertIsNone(manifest["agent"]["encoder_backend"])

        self.judge_each(False, check)


class Offline(VoiceCell):
    def profile_text(self, seed):
        """Force a never-reconnected test call by blacking out the new path at rotation."""
        profile = tomllib.loads(super().profile_text(seed))
        rotation, = profile["up"]["steps"]
        rotation["loss"] = 1.0
        profile["down"]["steps"] = [dict(at=rotation["at"], loss=1.0)]
        return tomli_w.dumps(profile)


class MoqJsStagedRebindOffline(StagedRebind):
    CELLS = tuple(Offline(row, "nat-rebind") for row in ROWS)
    RUNTIMES = ("bun",)

    def test_the_initial_catalog_survives_disconnect(self):
        def check(manifest, backend):
            self.assertEqual(backend["phase_evidence"][0]["loss_by_direction"], dict(up=1, down=1))
            self.assertEqual(backend["rebinds"], 0)
            self.assertEqual(manifest["sessions"], 1)
            self.assertIsNone(manifest["agent"]["encoder_backend"])
            self.assertEqual(manifest["negotiated_codec"], "opus")

        self.judge_each(False, check)


if __name__ == "__main__":
    unittest.main()
