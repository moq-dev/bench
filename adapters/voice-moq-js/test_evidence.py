import unittest

from evidence import FRAME, playout, receipt_lag


class Playout(unittest.TestCase):
    def test_packets_are_dated_at_hand_off(self):
        arrivals = [1000 + 20 * i + jitter for i, jitter in enumerate((0, -5, 0.005, 3, 0))]
        self.assertEqual(playout(arrivals), [
            {"sample": 0, "capture_ms": 1000}, {"sample": 3 * FRAME, "capture_ms": 1063}])

    def test_a_stall_delays_the_rest_of_the_turn(self):
        # Three packets land together after 500 ms. They still take 60 ms to play.
        self.assertEqual(playout([0, 500, 500, 500, 555, 700]), [
            {"sample": 0, "capture_ms": 0},
            {"sample": FRAME, "capture_ms": 500},
            {"sample": 5 * FRAME, "capture_ms": 700},
        ])


class ReceiptLag(unittest.TestCase):
    def test_unsent_silence_is_not_lateness(self):
        # A second of silence between the packets was never sent.
        self.assertEqual(receipt_lag([1030, 1050, 2070], [0, 20_000, 1_040_000]), 0)
        self.assertEqual(receipt_lag([1030, 1050, 2570], [0, 20_000, 1_040_000]), 500)


if __name__ == "__main__":
    unittest.main()
