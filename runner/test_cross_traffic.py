"""Unit and Linux-kernel checks for runner-owned competing TCP traffic."""

import random
import unittest

from . import netns, cross_traffic
from .test_cross_traffic_helpers import TroughTracker
from .testing import in_netns, on_linux


class CrossTrafficSchema(unittest.TestCase):
    def setUp(self):
        self.rate = {"bits_per_second": 4_000_000, "burst": 1500, "queue": "1s"}

    def test_defaults_and_schedule(self):
        config = {"rate": self.rate, "cross_traffic": {"start": "10s", "stop": "25s"}}
        self.assertEqual(netns.cross_traffic_spec(config)["flows"], 1)
        self.assertEqual(cross_traffic.cross_traffic_queue_bytes(config), 500_000)
        self.assertEqual(cross_traffic.cross_traffic_schedule(config, 1_000_000), (1_010_000, 1_025_000))

    def test_prefill_is_explicit_and_deterministic(self):
        config = {"rate": self.rate, "cross_traffic": {"start": "0s", "stop": "2s", "pre_fill": "1500ms"}}
        self.assertEqual(cross_traffic.cross_traffic_schedule(config, 2_000_000), (2_000_000 - 1500, 2_002_000))
        with self.assertRaisesRegex(ValueError, "before the monotonic clock"):
            cross_traffic.cross_traffic_schedule({"rate": self.rate, "cross_traffic": {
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
            cross_traffic.verify_cross_traffic_evidence(evidence, config)


class TroughTrackerTests(unittest.TestCase):
    """Samples are (seconds, backlog, drops) on a queue that takes one second to drain."""

    STARTUP = ((0, 201_362, 0), (1, 400_000, 0), (2, 499_620, 1), (3, 100_000, 1), (4, 420_000, 1))
    STEADY = ((5, 499_620, 2), (6, 349_734, 2), (7, 400_000, 2))

    def track(self, samples, *, queue=500_000, stop=1000):
        tracker = TroughTracker(queue, 1000, stop * 1000)
        for at, backlog, drops in samples:
            tracker.observe(backlog, drops, at * 1000)
        return tracker

    def test_arms_only_after_fill_and_skips_the_startup_recovery(self):
        self.assertIsNone(self.track(((0, 201_362, 0), (1, 199_848, 0))).armed_at_ms)
        tracker = self.track(self.STARTUP + self.STEADY)
        self.assertEqual(tracker.armed_at_ms, 1000)
        self.assertEqual(tracker.result(), 349_734)

    def test_startup_drops_split_across_samples_stay_in_the_startup_cycle(self):
        levels = ((150_000, 0), (187_000, 20), (186_000, 20), (187_000, 45), (120_000, 45), (31_794, 45),
                  (100_000, 45), (155_000, 45), (187_000, 46), (137_000, 46), (155_000, 46))
        for burst in (20, 45):
            samples = [(index / 2, backlog, burst if drops == 20 else drops)
                       for index, (backlog, drops) in enumerate(levels)]
            with self.subTest(burst=burst):
                self.assertEqual(self.track(samples, queue=187_500).result(), 137_000)

    def test_retransmit_drops_stay_in_the_startup_cycle(self):
        # Traced at 1 Mbit/s: a partial dip, more drops one queue delay later, then the drain.
        samples = ((0, 499_620, 1), (.5, 415_000, 1), (1, 499_620, 2), (3, 100_000, 2), (4, 420_000, 2),
                   (5, 499_620, 3), (6, 349_734, 3), (7, 400_000, 3))
        self.assertEqual(self.track(samples).result(), 349_734)

    def test_startup_recovery_need_not_fall_below_the_fill_level(self):
        startup = ((0, 499_620, 1), (1, 401_210, 1), (2, 420_000, 1), (3, 440_000, 1))
        self.assertEqual(self.track(startup + self.STEADY).result(), 349_734)

    def test_late_samples_do_not_start_an_epoch(self):
        # The sampler stalls for three queue delays inside the startup recovery.
        samples = ((0, 499_620, 1), (.5, 440_000, 1), (3.5, 499_620, 2), (4, 100_000, 2), (4.5, 400_000, 2))
        with self.assertRaisesRegex(ValueError, "no complete"):
            self.track(samples).result()

    def test_steady_wobble_and_split_drops_keep_the_trough(self):
        steady = ((5, 390_000, 2), (5.1, 393_028, 2), (5.2, 389_000, 3), (6, 150_000, 3), (7, 400_000, 3))
        self.assertEqual(self.track(self.STARTUP + steady).result(), 150_000)
        with self.assertRaisesRegex(ValueError, "no complete"):
            self.track(self.STARTUP + steady[:3]).result()

    def test_covers_every_steady_cycle(self):
        later = ((8, 440_000, 2), (9, 499_620, 3), (10, 150_000, 3))
        self.assertEqual(self.track(self.STARTUP + self.STEADY + later).result(), 150_000)

    def test_rejects_windows_without_a_complete_steady_cycle(self):
        samples = self.STARTUP + self.STEADY
        for count, message in ((1, "never reached the fill"), (2, "no tbf drop"), (3, "no complete"),
                               (5, "no complete"), (6, "no complete"), (7, "no complete")):
            with self.subTest(count=count), self.assertRaisesRegex(ValueError, message):
                self.track(samples[:count]).result()

    def test_excludes_stop_edge_samples(self):
        samples = self.STARTUP + self.STEADY + ((8, 100_000, 2),)
        self.assertEqual(self.track(samples, stop=8).result(), 349_734)
        self.assertEqual(self.track(samples, stop=8.1).result(), 100_000)
        with self.assertRaisesRegex(ValueError, "no complete"):
            self.track(samples, stop=7).result()

    def test_rejects_counter_regression(self):
        with self.assertRaisesRegex(ValueError, "moved backwards"):
            self.track(((0, 400_000, 2), (1, 400_000, 1)))

    def test_sample_placement_does_not_change_the_measured_cycles(self):
        """Any sampling phase and jitter must bound the same steady cycles."""
        for seed in range(500):
            rng = random.Random(seed)
            queue = rng.choice((187_500, 500_000))
            full = queue // netns.FRAME
            # One (frames, drops) entry per 10 ms of a queue that takes one second to drain.
            trace, drops = [(round(full * tick / 200), 0) for tick in range(200)], 0

            def burst(ticks):
                nonlocal drops
                for _ in range(ticks):
                    drops += rng.randint(0, 2)
                    trace.append((full - rng.randint(0, 2), drops))
                drops += 1
                trace.append((full, drops))

            def move(start, end, ticks):
                trace.extend((round(start + (end - start) * tick / ticks), drops) for tick in range(ticks))

            startup, steady = rng.uniform(.1, .82), [rng.uniform(.5, .82) for _ in range(rng.randint(1, 3))]
            for index, trough in enumerate((startup, *steady)):
                burst(rng.randint(0, 100))
                if index == 0 and rng.random() < .5:
                    # The retransmissions overflow the queue again one round trip later.
                    move(full, .83 * full, 50)
                    move(.83 * full, full, 50)
                    burst(10)
                low = int(trough * full)
                move(full, low, rng.randint(60, 150))
                trace += [(low, drops)] * 30
                move(low, .97 * full, rng.choice((130, 400)))
                if rng.random() < .5:
                    trace += [(int(.97 * full), drops)] * 30
            samples, at = [], rng.uniform(0, 20)
            while at < len(trace):
                level, count = trace[int(at)]
                samples.append((at / 100, level * netns.FRAME, count))
                at += rng.uniform(1, 20)
            with self.subTest(seed=seed):
                expected = min(int(trough * full) for trough in steady) * netns.FRAME
                self.assertEqual(self.track(samples, queue=queue).result(), expected)


@on_linux
class LiveCrossTraffic(unittest.TestCase):
    def test_cubic_fills_a_byte_bounded_fifo(self):
        script = r'''
import select
from runner import netns, cross_traffic
from runner.test_cross_traffic_helpers import TroughTracker
netns.check_support()
up, down = netns.Link("veth-a"), netns.Link("veth-b", "peer")
links = {"up": up, "down": down}
netns.setup("peer", "veth-a", "veth-b")
profile = {"delay": "0ms", "rate": {"bits_per_second": 4_000_000, "burst": 1500, "queue": "1s"},
           "cross_traffic": {"start": "0s", "stop": "20s"}}
netns.impair(up, profile, 1)
netns.impair(down, {}, 1)
up.count_egress(cross_traffic=True)
down.count_egress(cross_traffic=True)
traffic = cross_traffic.CrossTraffic("peer", "up", profile, links)
start, stop = netns.now() + 100, netns.now() + 20100
traffic.start(start, stop)
queue = cross_traffic.cross_traffic_queue_bytes(profile)
tracker = TroughTracker(queue, 1000, stop)
while netns.now() < stop:
    if traffic.sender is not None and traffic.sender.poll() is not None:
        raise RuntimeError("cross-traffic sender exited during trough capture")
    reading = {"up": up.counters(), "down": down.counters()}
    traffic.sample(reading)
    backlog = cross_traffic.bottleneck_qdisc(reading["up"]["qdiscs"])["backlog"]
    sampled_at = netns.now()
    tracker.observe(backlog, cross_traffic.bottleneck_qdisc(reading["up"]["qdiscs"]).get("drops", 0), sampled_at)
    select.select([], [], [], .05)
# Keep the observer live across the sender stop edge.  The sink's RST handling
# must not turn a normal stop into a rejected-peer failure.
while netns.now() < stop + 1000:
    traffic.sample({"up": up.counters(), "down": down.counters()})
    select.select([], [], [], .05)
traffic.stop()
traffic.sample({"up": up.counters(), "down": down.counters()})
snapshot = {"up": up.counters(filters=True), "down": down.counters(filters=True)}
offered = netns.cross_traffic_counter(snapshot["up"]["egress_filters"])["bytes"]
delivered = netns.cross_traffic_counter(snapshot["down"]["ingress_filters"])["bytes"]
traffic.evidence(offered, delivered)
print(traffic.peak_backlog_bytes, int(tracker.armed_at_ms - traffic.scheduled_start_ms), tracker.result(), offered, delivered)
'''
        peak, fill_ms, trough, offered, delivered = map(int, in_netns("-c", script).strip().split())
        self.assertGreaterEqual(peak, 400_000)
        self.assertGreaterEqual(fill_ms, 0)
        self.assertLess(fill_ms, 10_000)
        self.assertGreaterEqual(trough, 200_000)
        self.assertGreater(offered, 0)
        self.assertGreater(delivered, 0)

    def test_downlink_cubic_uses_the_peer_namespace(self):
        script = r'''
import select
from runner import netns, cross_traffic
from runner.test_cross_traffic_helpers import TroughTracker
netns.check_support()
up, down = netns.Link("veth-a"), netns.Link("veth-b", "peer")
links = {"up": up, "down": down}
netns.setup("peer", "veth-a", "veth-b")
profile = {"delay": "0ms", "rate": {"bits_per_second": 1_000_000, "burst": 1500, "queue": "1.5s"},
           "cross_traffic": {"start": "0s", "stop": "20s", "pre_fill": True, "min_start_backlog_ratio": 0.4}}
netns.impair(up, {}, 1)
netns.impair(down, profile, 1)
up.count_egress(cross_traffic=True)
down.count_egress(cross_traffic=True)
traffic = cross_traffic.CrossTraffic("peer", "down", profile, links)
traffic.prefill()
queue = cross_traffic.cross_traffic_queue_bytes(profile)
prefill_started = traffic.scheduled_start_ms
while True:
    if netns.now() - prefill_started >= 10_000:
        raise RuntimeError("cross-traffic pre-fill exceeded the measured fill bound")
    if traffic.sender is not None and traffic.sender.poll() is not None:
        raise RuntimeError("cross-traffic sender exited during pre-fill")
    reading = {"up": up.counters(), "down": down.counters()}
    traffic.sample(reading)
    qdisc = cross_traffic.bottleneck_qdisc(reading["down"]["qdiscs"])
    if qdisc["backlog"] >= .8 * queue:
        anchor = netns.now()
        anchor_reading = reading
        break
    select.select([], [], [], .05)
traffic.mark_anchor(anchor_reading, anchor)
tracker = TroughTracker(queue, 1500, traffic.scheduled_stop_ms)
anchor_qdisc = cross_traffic.bottleneck_qdisc(anchor_reading["down"]["qdiscs"])
tracker.observe(anchor_qdisc["backlog"], anchor_qdisc.get("drops", 0), anchor)
while netns.now() < traffic.scheduled_stop_ms:
    if traffic.sender is not None and traffic.sender.poll() is not None:
        raise RuntimeError("cross-traffic sender exited during trough capture")
    reading = {"up": up.counters(), "down": down.counters()}
    traffic.sample(reading)
    qdisc = cross_traffic.bottleneck_qdisc(reading["down"]["qdiscs"])
    tracker.observe(qdisc["backlog"], qdisc.get("drops", 0), netns.now())
    select.select([], [], [], .05)
traffic.stop()
snapshot = {"up": up.counters(filters=True), "down": down.counters(filters=True)}
offered = traffic._sender_report["offered_bytes"]
sent = netns.cross_traffic_counter(snapshot["down"]["egress_filters"])["bytes"]
delivered = netns.cross_traffic_counter(snapshot["up"]["ingress_filters"])["bytes"]
traffic.evidence(sent, delivered)
print(traffic.peak_backlog_bytes, traffic.start_backlog_bytes,
      int(tracker.armed_at_ms - traffic.scheduled_start_ms), tracker.result(), offered, sent, delivered)
'''
        peak, start_backlog, fill_ms, trough, offered, sent, delivered = map(int, in_netns("-c", script).strip().split())
        self.assertGreaterEqual(peak, 150_000)
        self.assertGreaterEqual(start_backlog, 75_000)
        self.assertGreaterEqual(fill_ms, 0)
        self.assertLess(fill_ms, 10_000)
        self.assertGreaterEqual(trough, 75_000)
        self.assertGreater(offered, 0)
        self.assertGreater(sent, 0)
        self.assertGreater(delivered, 0)

    def test_media_clsact_counters_isolate_zero_media(self):
        script = r'''
import select, socket, subprocess, sys, time
from runner import netns, cross_traffic
netns.check_support()
up, down = netns.Link("veth-a"), netns.Link("veth-b", "peer")
links = {"up": up, "down": down}
netns.setup("peer", "veth-a", "veth-b")
profile = {"delay": "0ms", "rate": {"bits_per_second": 4_000_000, "burst": 1500, "queue": "1s"},
           "cross_traffic": {"start": "0s", "stop": "12s"}}
netns.impair(up, profile, 1)
netns.impair(down, {}, 1)
up.count_egress(cross_traffic=True)
down.count_egress(cross_traffic=True)
sink_script = r"""import socket, sys
sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
sock.bind((sys.argv[1], int(sys.argv[2])))
print("ready", flush=True)
while sock.recv(65536): pass
"""
sink = subprocess.Popen(["ip", "netns", "exec", "peer", *netns.ROLE, sys.executable, "-c", sink_script,
                         netns.PEER_IP, "50000"], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
if sink.stdout is None or not select.select([sink.stdout], [], [], 1)[0] or sink.stdout.readline().strip() != "ready":
    raise RuntimeError("media sink failed to bind")
traffic = cross_traffic.CrossTraffic("peer", "up", profile, links)
start, stop = netns.now() + 100, netns.now() + 12100
traffic.start(start, stop)
anchor = netns.now() + 500
while netns.now() < anchor:
    traffic.sample({"up": up.counters(), "down": down.counters()})
    select.select([], [], [], .05)
media = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
media.bind((netns.IMPAIRED_IP, 50001))
payload = bytes(1200)
for _ in range(20):
    media.sendto(payload, (netns.PEER_IP, 50000))
expected = (len(payload) + 20 + 8 + netns.ETHERNET) * 20
deadline = time.monotonic() + 1.5
while True:
    with_media = {"up": up.counters(filters=True), "down": down.counters(filters=True)}
    with_counts = cross_traffic.cross_traffic_counters(with_media, "up")
    if with_counts["media_delivered"]["bytes"] >= expected or time.monotonic() >= deadline:
        break
    time.sleep(.05)
for _ in range(20):
    traffic.sample({"up": up.counters(), "down": down.counters()})
    select.select([], [], [], .05)
without_media = {"up": up.counters(filters=True), "down": down.counters(filters=True)}
without_counts = cross_traffic.cross_traffic_counters(without_media, "up")
while netns.now() < stop:
    traffic.sample({"up": up.counters(), "down": down.counters()})
    select.select([], [], [], .05)
traffic.stop()
final = {"up": up.counters(filters=True), "down": down.counters(filters=True)}
final_counts = cross_traffic.cross_traffic_counters(final, "up")
traffic.evidence(final_counts["cross_traffic_offered"]["bytes"], final_counts["cross_traffic_delivered"]["bytes"])
media.close()
sink.terminate(); sink.wait()
print(with_counts["media_offered"]["bytes"], with_counts["media_delivered"]["bytes"],
      without_counts["media_offered"]["bytes"] - with_counts["media_offered"]["bytes"],
      without_counts["media_delivered"]["bytes"] - with_counts["media_delivered"]["bytes"],
      final_counts["cross_traffic_offered"]["bytes"])
'''
        offered, delivered, idle_offered, idle_delivered, cross = map(int, in_netns("-c", script).strip().split())
        expected = (1200 + 20 + 8 + netns.ETHERNET) * 20
        self.assertLessEqual(abs(offered - expected), netns.FRAME)
        self.assertLessEqual(abs(delivered - expected), netns.FRAME)
        self.assertLessEqual(idle_offered, netns.FRAME)
        self.assertLessEqual(idle_delivered, netns.FRAME)
        self.assertGreater(cross, 0)
