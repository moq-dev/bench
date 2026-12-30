"""Unit and Linux-kernel checks for runner-owned competing TCP traffic."""

import select
import unittest

from . import netns
from .testing import in_netns, on_linux


class CrossTrafficSchema(unittest.TestCase):
    def setUp(self):
        self.rate = {"bits_per_second": 4_000_000, "burst": 1500, "queue": "1s"}

    def test_defaults_and_schedule(self):
        config = {"rate": self.rate, "cross_traffic": {"start": "10s", "stop": "25s"}}
        self.assertEqual(netns.cross_traffic_spec(config)["flows"], 1)
        self.assertEqual(netns.cross_traffic_queue_bytes(config), 500_000)
        self.assertEqual(netns.cross_traffic_schedule(config, 1_000_000), (1_010_000, 1_025_000))

    def test_prefill_is_explicit_and_deterministic(self):
        config = {"rate": self.rate, "cross_traffic": {"start": "0s", "stop": "2s", "pre_fill": "1500ms"}}
        self.assertEqual(netns.cross_traffic_schedule(config, 2_000_000), (2_000_000 - 1500, 2_002_000))
        with self.assertRaisesRegex(ValueError, "before the monotonic clock"):
            netns.cross_traffic_schedule({"rate": self.rate, "cross_traffic": {
                "start": "0s", "stop": "1s", "pre_fill": True}}, 100)

    def test_schema_rejects_unbounded_or_non_cubic_flow(self):
        for cross in (
            {"start": "0s", "stop": "1s", "flows": 0},
            {"start": "0s", "stop": "1s", "flows": netns.MAX_CROSS_TRAFFIC_FLOWS + 1},
            {"start": "0s", "stop": "1s", "cc": "reno"},
            {"start": "1s", "stop": "1s"},
        ):
            with self.subTest(cross=cross), self.assertRaises(ValueError):
                netns.cross_traffic_spec({"rate": self.rate, "cross_traffic": cross})

    def test_packet_voice_path_cannot_silently_use_packet_queue(self):
        with self.assertRaisesRegex(ValueError, "byte-bounded tbf"):
            netns.packet_queue({"delay": "1ms", "rate": self.rate,
                               "cross_traffic": {"start": "0s", "stop": "1s"}})


class CrossTrafficCounters(unittest.TestCase):
    def filters(self, **values):
        return [{"pref": pref, "options": {"actions": [{"stats": {
            "bytes": count, "packets": count // 100}}]}} for pref, count in values.items()]

    def test_media_and_cross_port_filters_are_separate(self):
        filters = self.filters(**{"10": 1000, "11": 2000, "20": 5000})
        # JSON tc uses integer preferences.  The helper must not classify a
        # large TCP flow as media merely because it was observed first.
        filters = [{**row, "pref": int(row["pref"])} for row in filters]
        self.assertEqual(netns.media_counter(filters)["bytes"], 5000)
        self.assertEqual(netns.cross_traffic_counter(filters)["bytes"], 3000)

    def test_old_single_matchall_counter_stays_supported(self):
        filters = self.filters(**{"0": 1234})
        filters[0]["pref"] = 0
        self.assertEqual(netns.offered(filters), {"bytes": 1234, "packets": 12})

    def test_evidence_rejects_a_false_queue_fill(self):
        rate = {"bits_per_second": 4_000_000, "burst": 1500, "queue": "1s"}
        config = {"rate": rate, "cross_traffic": {"start": "0s", "stop": "1s"}}
        evidence = {"protocol": "tcp", "cc": "cubic", "port": netns.CROSS_TRAFFIC_PORT,
                    "flows": 1, "queue_bytes": 500_000, "scheduled_start_ms": 10,
                    "actual_start_ms": 11, "scheduled_stop_ms": 20, "actual_stop_ms": 21,
                    "offered_bytes": 100, "delivered_bytes": 100, "peak_backlog_bytes": 1}
        with self.assertRaisesRegex(ValueError, "peak backlog"):
            netns.verify_cross_traffic_evidence(evidence, config)


@on_linux
class LiveCrossTraffic(unittest.TestCase):
    def test_cubic_fills_a_byte_bounded_fifo(self):
        script = r'''
import select
from runner import netns
netns.check_support()
up, down = netns.Link("veth-a"), netns.Link("veth-b", "peer")
links = {"up": up, "down": down}
netns.setup("peer", "veth-a", "veth-b")
profile = {"delay": "0ms", "rate": {"bits_per_second": 4_000_000, "burst": 1500, "queue": "1s"},
           "cross_traffic": {"start": "0s", "stop": "10s"}}
netns.impair(up, profile, 1)
netns.impair(down, {}, 1)
up.count_egress(cross_traffic=True)
down.count_egress(cross_traffic=True)
traffic = netns.CrossTraffic("peer", "up", profile, links)
start, stop = netns.now() + 100, netns.now() + 10100
traffic.start(start, stop)
while netns.now() < stop:
    traffic.sample({"up": up.counters(), "down": down.counters()})
    select.select([], [], [], .05)
traffic.stop()
traffic.sample({"up": up.counters(), "down": down.counters()})
snapshot = {"up": up.counters(filters=True), "down": down.counters(filters=True)}
offered = netns.cross_traffic_counter(snapshot["up"]["egress_filters"])["bytes"]
delivered = netns.cross_traffic_counter(snapshot["down"]["ingress_filters"])["bytes"]
traffic.evidence(offered, delivered)
print(traffic.peak_backlog_bytes, offered, delivered)
'''
        peak, offered, delivered = map(int, in_netns("-c", script).strip().split())
        self.assertGreaterEqual(peak, 400_000)
        self.assertGreater(offered, 0)
        self.assertGreater(delivered, 0)

    def test_downlink_cubic_uses_the_peer_namespace(self):
        script = r'''
import select
from runner import netns
netns.check_support()
up, down = netns.Link("veth-a"), netns.Link("veth-b", "peer")
links = {"up": up, "down": down}
netns.setup("peer", "veth-a", "veth-b")
profile = {"delay": "0ms", "rate": {"bits_per_second": 1_000_000, "burst": 1500, "queue": "1.5s"},
           "cross_traffic": {"start": "0s", "stop": "10s", "pre_fill": True, "min_start_backlog_ratio": 0.1}}
netns.impair(up, {}, 1)
netns.impair(down, profile, 1)
up.count_egress(cross_traffic=True)
down.count_egress(cross_traffic=True)
traffic = netns.CrossTraffic("peer", "down", profile, links)
start, stop = netns.now() + 100, netns.now() + 10100
traffic.prefill(stop)
anchor = netns.now() + 2000
while netns.now() < anchor:
    traffic.sample({"up": up.counters(), "down": down.counters()})
    select.select([], [], [], .05)
traffic.mark_anchor({"up": up.counters(), "down": down.counters()}, anchor)
while netns.now() < stop:
    traffic.sample({"up": up.counters(), "down": down.counters()})
    select.select([], [], [], .05)
traffic.stop()
snapshot = {"up": up.counters(filters=True), "down": down.counters(filters=True)}
offered = traffic._sender_report["offered_bytes"]
sent = netns.cross_traffic_counter(snapshot["down"]["egress_filters"])["bytes"]
delivered = netns.cross_traffic_counter(snapshot["up"]["ingress_filters"])["bytes"]
traffic.evidence(sent, delivered)
print(traffic.peak_backlog_bytes, offered, sent, delivered)
'''
        peak, offered, sent, delivered = map(int, in_netns("-c", script).strip().split())
        self.assertGreaterEqual(peak, 150_000)
        self.assertGreater(offered, 0)
        self.assertGreater(sent, 0)
        self.assertGreater(delivered, 0)
