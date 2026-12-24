"""The live echo loop must reproduce the echo the grader scores against."""

import importlib
import unittest

import numpy as np

from adapters.voice_session import impulse
from grader.stamp import pilot
from grader.voice.rir import synthesize_echo

device = importlib.import_module("adapters.voice-webrtc-livekit.device")


class Echo(unittest.TestCase):
    def test_streamed_echo_matches_grader(self):
        noise = np.random.default_rng(7)
        near, render = (np.rint(noise.normal(0, level, 24_000)).astype(np.int32) for level in (3000, 900))
        near[12_000:] = 0
        rir = np.rint(noise.normal(0, 4000, 7001) * np.exp(-np.arange(7001) / 900)).astype("<i2")
        for enr in (0, -6):
            taps = impulse(near + pilot(len(near)), render + pilot(len(render)), rir, 80, enr)
            room = device.Room(taps)
            # The room returns each block's echo while that block plays.
            heard = np.concatenate([room.render(block) for block in render.reshape(-1, device.STEP)])
            expected = synthesize_echo(render, rir, 80, near, enr)
            self.assertFalse(heard[:80 * 48 - 1].round(3).any())
            np.testing.assert_allclose(heard, expected, atol=0.05)


if __name__ == "__main__":
    unittest.main()
