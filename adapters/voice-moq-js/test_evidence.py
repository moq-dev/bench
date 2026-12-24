import socket
import struct
import unittest

import numpy as np

from evidence import FRAME, RATE, echo_gain, playout, receipt_lag, source, udp_sockets
from grader.voice.rir import convolve_rir, synthesize_echo


def packet(sender, port, protocol=socket.IPPROTO_UDP, options=b""):
    header = bytes([0x40 | (5 + len(options) // 4)]) + bytes(8) + bytes([protocol]) + bytes(2)
    return header + socket.inet_aton(sender) + bytes(4) + options + struct.pack("!HHHH", 40000, port, 8, 0)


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


class Sockets(unittest.TestCase):
    def test_proc_table(self):
        table = ("  sl  local_address rem_address   st\n"
                 "  1: 0100E70A:9C40 0200E70A:1F90 01 00000000:00000000\n")
        self.assertEqual(list(udp_sockets(table)), [("10.231.0.1:40000", "10.231.0.2:8080")])

    def test_only_media_packets_name_a_peer(self):
        self.assertEqual(source(packet("10.231.0.3", 443), 443), "10.231.0.3:40000")
        self.assertEqual(source(packet("10.231.0.3", 443, options=bytes(8)), 443), "10.231.0.3:40000")
        self.assertIsNone(source(packet("10.231.0.3", 80), 443))
        self.assertIsNone(source(packet("10.231.0.3", 443, socket.IPPROTO_TCP), 443))
        self.assertIsNone(source(packet("10.231.0.3", 443)[:22], 443))


class Echo(unittest.TestCase):
    def test_gain_reproduces_the_graded_echo(self):
        noise = np.random.default_rng(1).normal(0, 2000, (2, RATE))
        near, reply = noise.astype(int)
        rir = np.r_[np.int16(20000), np.zeros(500, "i2"), np.int16(8000)]
        room = convolve_rir(reply, rir, 80)[:RATE]
        np.testing.assert_allclose(room * echo_gain(near, reply, rir, 80, 6), synthesize_echo(reply, rir, 80, near, 6))


if __name__ == "__main__":
    unittest.main()
