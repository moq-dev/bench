"""Fail closed on ambiguous relay metrics and missing layer counters."""

import unittest

from evidence import downstream, upstream


class Evidence(unittest.TestCase):
    def test_relay_direction(self):
        subscriber = 'moq_relay_bytes_total{tier="",role="subscriber"} 121\n'
        other = ('moq_relay_bytes_total{tier="",role="publisher"} 400\n'
                 'moq_relay_wire_tx_bytes_total{tier=""} 490\n')
        self.assertEqual(downstream(other + subscriber), 121)
        for invalid in (other, subscriber * 2, subscriber.replace("121", "0")):
            with self.assertRaises(ValueError):
                downstream(invalid)

    def test_ladder(self):
        layers = [{"bytes": size, "catalog": {"codec": codec}} for size, codec in
                  [(120, "avc3.4D401F"), (30, "avc1.4D401F"), (10, "opus")]]
        self.assertEqual(upstream(layers), 160)
        # An unselected rung is still advertised but never encodes.
        layers[0]["bytes"] = 0
        self.assertEqual(upstream(layers), 40)
        for broken in (layers[:-1], layers[1:], [*layers[:2], {"catalog": {"codec": "opus"}}],
                       [*layers[:2], {"bytes": 10, "catalog": {"codec": "aac"}}]):
            with self.assertRaises(ValueError):
                upstream(broken)
