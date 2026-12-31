"""The live echo loop must reproduce the echo the grader scores against."""

import unittest

import numpy as np

from adapters.chromium.room import STEP, Room, impulse
from grader.audio import VOICE_PILOT, pilot
from grader.voice.rir import convolve_rir, synthesize_echo
from runner.voice.inputs import echo_gain


class Echo(unittest.TestCase):
    def setUp(self):
        noise = np.random.default_rng(7)
        self.near, self.reply = (np.rint(noise.normal(0, level, 24_000)).astype(np.int32) for level in (3000, 900))
        self.near[12_000:] = 0
        self.rir = np.rint(noise.normal(0, 4000, 7001) * np.exp(-np.arange(7001) / 900)).astype("<i2")

    def gain(self, near, enr, chip=None, seed=1):
        """Return the gain from the clips as they are pinned, with their stamp."""
        corpus = VOICE_PILOT if chip is None else {**VOICE_PILOT, "pilot_seed": seed, "pilot_chip_samples": chip, "pilot_chip_rate_hz": 48_000 / chip}
        stamped = [clip + pilot(len(clip), corpus) for clip in (near, self.reply)]
        return echo_gain(*stamped, self.rir, 80, enr, corpus)

    def test_streamed_echo_matches_grader(self):
        for enr in (0, -6):
            room = Room(impulse(self.rir, 80, self.gain(self.near, enr)))
            # The room returns each block's echo while that block plays.
            heard = np.concatenate([room.render(block) for block in self.reply.reshape(-1, STEP)])
            self.assertFalse(heard[:80 * 48 - 1].round(3).any())
            np.testing.assert_allclose(heard, synthesize_echo(self.reply, self.rir, 80, self.near, enr), atol=0.05)

    def test_gain_scales_the_graded_echo(self):
        # The caller's turn may be shorter than the reply that it interrupts.
        near = self.near[:12_000]
        room = convolve_rir(self.reply, self.rir, 80)[:len(self.reply)]
        for chip, seed in ((8, 1), (11, 3)):
            with self.subTest(chip=chip, seed=seed):
                np.testing.assert_allclose(room * self.gain(near, 6, chip, seed), synthesize_echo(self.reply, self.rir, 80, self.near, 6))


if __name__ == "__main__":
    unittest.main()
