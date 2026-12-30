"""Check the uncancelled echo path for both MoQ JS rows in the selected Voice epoch."""

import json
import unittest

import numpy as np

from adapters.voice_live import ROOM, Live
from grader.audio import read_wav
from grader.stamp import VOICE_ROLES
from grader.voice import registry
from grader.voice.rir import VAD_RMS, convolve_rir, window_power
from grader.voice.clock import _clock
from runner.voice.matrix import AEC, POLICY, VoiceCell

ROWS = ("moq-js-direct", "moq-js-relay")


def offset(signal, reference):
    """Return where the reference best matches inside the signal, in milliseconds."""
    size = 1 << (len(signal) + len(reference)).bit_length()
    peak = int(np.fft.irfft(np.fft.rfft(signal, size) * np.conj(np.fft.rfft(reference, size)), size).argmax())
    return (peak if peak < size // 2 else peak - size) / 48


class Echo(Live):
    # Keep the reply playing beyond the near-end turn to exercise the room drain.
    REPLY_S = 11.5
    RUNTIMES = ("bun",)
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
