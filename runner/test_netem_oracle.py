"""Check what the kernel does with random impairments, between two unprivileged namespaces.

Every timing bound holds however late a busy host runs a process: a probe can only look slower than
it was, so nothing here needs an idle machine.
"""

import json
import math
import random
import socket
import subprocess
import sys
import time
import unittest

from . import netns
from .testing import in_netns, on_linux

LINK = netns.Link("veth-a")
# Bytes that UDP, IP and Ethernet add to a datagram.
HEADERS = 8 + 20 + netns.ETHERNET
CASES = 16
# Read the counters between this many runs of probes.
PARTS = 10
# netem's normal table ends four deviations out.
DEVIATIONS = 4
# The kernel keeps rates in whole bytes, and times in ticks of 64 ns.
TICK_S = 1e-6

ECHO = f"""
import socket, time
sock = socket.socket(type=socket.SOCK_DGRAM)
sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 1 << 23)
sock.bind(({netns.PEER_IP!r}, 5000))
print(flush=True)
while True:
    data, sender = sock.recvfrom(2000)
    sock.sendto(data[:4] + time.monotonic_ns().to_bytes(8), sender)
"""


def generate(seed):
    """Draw one valid profile, its next rate, and probes that offer more than it carries."""
    draw = random.Random(seed)
    rate = draw.randrange(1_000_000, 8_000_000, 8)
    burst = draw.randrange(1500, 6000)
    queue_ms = draw.randrange(math.ceil(netns.FRAME * 8000 / min(rate, 1_000_000)) + 1, 200)
    config = dict(delay=f"{draw.randrange(5, 60)}ms", rate=dict(bits_per_second=rate, burst=burst, queue=f"{queue_ms}ms"))
    if seed % 2:
        config |= dict(jitter=f"{draw.randrange(1, 6)}ms", jitter_model="gaussian")
    if seed % 4 > 1:
        config |= dict(loss=draw.randrange(1, 30) / 100)
    return dict(config=config, step=draw.randrange(1_000_000, 8_000_000, 8), seed=draw.randrange(1, 2**32),
                size=draw.randrange(200, 1472), count=150)


class Probes:
    """Echo numbered datagrams through the impaired queue, and time both ways."""

    def __init__(self):
        self.echo = subprocess.Popen(["ip", "netns", "exec", "peer", sys.executable, "-c", ECHO], stdout=subprocess.PIPE)
        self.echo.stdout.readline()
        self.sock = socket.socket(type=socket.SOCK_DGRAM)
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 1 << 23)
        self.sock.connect((netns.PEER_IP, 5000))
        self.next = 0

    def send(self, count, size, gap):
        """Send a paced run, and return when each left."""
        sent = {}
        for number in range(self.next, self.next + count):
            sent[number] = time.monotonic_ns()
            self.sock.send(number.to_bytes(4) + bytes(size - 4))
            time.sleep(gap)
        self.next += count
        return sent

    def receive(self):
        """Return when each probe arrived and when its echo did, once every packet the queue let out is back."""
        self.sock.settimeout(0.01)
        got = {}
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            try:
                data = self.sock.recv(2000)
                got[int.from_bytes(data[:4])] = int.from_bytes(data[4:]), time.monotonic_ns()
            except TimeoutError:
                root = LINK.batch()[0][0]
                if not root["backlog"] and len(got) == root["packets"]:
                    return got
        raise TimeoutError(f"{len(got)} probes returned, but the queue delivered {root['packets']}")


def reading():
    """Read the queues between two reads of what was offered to them."""
    before, queues, after = LINK.batch(LINK.egress, ("qdisc", "show", "dev", LINK.interface), LINK.egress)[:3]
    return dict(offered=[netns.offered(before)["bytes"], netns.offered(after)["bytes"]], qdiscs=queues)


def measure(probes, case):
    """Overload one profile, change its rate halfway, and drain it."""
    config, seed = case["config"], case["seed"]
    netns.impair(LINK, config, seed)
    LINK.count_egress()
    raw = [json.loads(subprocess.check_output(["tc", "-r", "-j", "qdisc", "show", "dev", LINK.interface]))]
    readings = [reading()]
    # Offer twice the faster rate, so that both rates fill the queue.
    gap = (case["size"] + HEADERS) * 8 / (2 * max(config["rate"]["bits_per_second"], case["step"]))
    sent = {}
    for part in range(PARTS):
        if part == PARTS // 2:
            stepped = [time.monotonic_ns()]
            netns.step(LINK, config, case["step"], seed)
            stepped.append(time.monotonic_ns())
            step_at = len(readings)
            readings.append(reading())
        sent |= probes.send(case["count"] // PARTS, case["size"], gap)
        readings.append(reading())
    got = probes.receive()
    readings.append(reading())
    raw.append(json.loads(subprocess.check_output(["tc", "-r", "-j", "qdisc", "show", "dev", LINK.interface])))
    LINK.tc("del", "root")
    LINK.tc("del", "clsact")
    return dict(sent=sent, got=got, stepped=stepped, step_at=step_at, readings=readings, raw=raw)


def packets(probes, case):
    """Change a Voice profile, which is one netem, while it holds packets."""
    config, seed = case["config"], case["seed"]
    netns.split(LINK)
    netns.impair_packets(LINK, config, seed)
    probes.send(40, case["size"], 0)
    before, after = netns.impair_packets(LINK, config, seed, dict(loss=1.0, bits_per_second=case["step"]),
                                         before=[("qdisc", "show", "dev", LINK.interface)],
                                         after=[("qdisc", "show", "dev", LINK.interface)])[:2]
    first = probes.next
    probes.send(20, case["size"], 0)
    got = probes.receive()
    LINK.tc("del", "root")
    return dict(before=before, after=after, first=first, got=list(got))


def main():
    netns.check_support()
    netns.setup("peer", LINK.interface, "veth-b")
    probes = Probes()
    results = [dict(staged=measure(probes, case), flat=packets(probes, case)) for case in map(generate, range(CASES))]
    json.dump(results, sys.stdout)


@on_linux
class Oracle(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cases = [generate(seed) for seed in range(CASES)]
        cls.results = json.loads(in_netns("-m", "runner.test_netem_oracle"))

    def each(self, kind):
        for seed, (case, result) in enumerate(zip(self.cases, self.results, strict=True)):
            yield self.subTest(seed=seed, case=case), case, result[kind]

    def check_netem(self, options, case):
        config = case["config"]
        self.assertEqual(options["seed"], case["seed"])
        self.assertAlmostEqual(options["delay"]["delay"], netns.duration(config["delay"]), 6)
        self.assertAlmostEqual(options["delay"]["jitter"], netns.duration(config.get("jitter", "0s")), 6)

    def test_parameters(self):
        """The kernel holds exactly what the profile asked for, before and after the step."""
        for context, case, result in self.each("staged"):
            with context:
                rate = case["config"]["rate"]
                for queues, bits_per_second in zip(result["raw"], (rate["bits_per_second"], case["step"]), strict=True):
                    split, path, bottleneck, _ = queues
                    self.assertEqual([queue["kind"] for queue in queues], ["tbf", "netem", "tbf", "clsact"])
                    self.check_netem(path["options"], case)
                    self.assertAlmostEqual(path["options"].get("loss-random", {}).get("loss", 0), case["config"].get("loss", 0), 6)
                    held = bottleneck["options"]
                    self.assertEqual(held["rate"] * 8, bits_per_second)
                    self.assertEqual(held["limit"], round(bits_per_second * netns.duration(rate["queue"]) / 8))
                    # tc converts the burst through 64 ns ticks.
                    self.assertAlmostEqual(held["burst"], rate["burst"] + netns.ETHERNET, delta=2)

    def test_delay_floor(self):
        """No probe beats the propagation delay, one way or round trip."""
        for context, case, result in self.each("staged"):
            with context:
                config = case["config"]
                floor = netns.duration(config["delay"]) - DEVIATIONS * netns.duration(config.get("jitter", "0s")) - TICK_S
                self.assertGreater(len(result["got"]), 0)
                for number, (arrived, echoed) in result["got"].items():
                    sent = result["sent"][number]
                    self.assertGreaterEqual((arrived - sent) / 1e9, floor)
                    self.assertGreaterEqual((echoed - sent) / 1e9, floor)

    def test_throughput(self):
        """All that has arrived by any moment fits in one burst, plus the rate for as long as it took."""
        best = 0
        for context, case, result in self.each("staged"):
            with context:
                config = case["config"]
                rates = config["rate"]["bits_per_second"], case["step"]
                wire = case["size"] + HEADERS
                burst = config["rate"]["burst"] + netns.ETHERNET + 2
                floor = netns.duration(config["delay"]) - DEVIATIONS * netns.duration(config.get("jitter", "0s"))
                start = min(result["sent"].values()) / 1e9 + floor
                begun, done = (at / 1e9 for at in result["stepped"])
                arrivals = sorted(arrived / 1e9 for arrived, _ in result["got"].values())
                for count, at in enumerate(arrivals, 1):
                    # The faster rate covers the whole time when the step was being applied.
                    spans = min(at, begun) - start, min(at, done) - begun, at - done
                    carried = sum(max(span, 0) * rate for span, rate in zip(spans, (rates[0], max(rates), rates[1]))) / 8
                    # tbf refills its bucket on any change (net/sched/sch_tbf.c, tbf_change).
                    bursts = 1 + (at >= begun)
                    self.assertLessEqual(count * wire, carried + bursts * burst + 1e-3)
                best = max(best, (len(arrivals) * wire - bursts * burst) / carried)
        # A late process only makes the link look slow, so one undisturbed case shows that it fills.
        self.assertGreater(best, 0.8)

    def test_accounting(self):
        """Every offered byte is delivered, dropped or still queued, and the counters only grow."""
        dropped = 0
        for context, case, result in self.each("staged"):
            with context:
                wire = case["size"] + HEADERS
                first, *_, last = readings = result["readings"]
                sent = case["count"] * wire
                self.assertEqual(last["offered"][1] - first["offered"][0], sent)
                root, path, bottleneck, _ = last["qdiscs"]
                self.assertEqual(root["bytes"], len(result["got"]) * wire)
                self.assertEqual(root["packets"] + root["drops"], case["count"])
                self.assertEqual((root["backlog"], root["qlen"]), (0, 0))
                lost = path["drops"] - bottleneck["drops"]
                self.assertEqual(lost > 0, "loss" in case["config"])
                dropped += bottleneck["drops"] > 0
                limit = max(queues[2]["options"]["limit"] for queues in result["raw"])
                for before, after in zip(readings, readings[1:]):
                    self.assertGreaterEqual(after["offered"][0], before["offered"][1])
                    for old, new in zip(before["qdiscs"], after["qdiscs"], strict=True):
                        self.assertEqual([old[key] for key in ("kind", "handle")], [new[key] for key in ("kind", "handle")])
                        for key in ("bytes", "packets", "drops"):
                            self.assertGreaterEqual(new[key], old[key])
                    (begun, held), (done, left) = ((item["qdiscs"][0]["bytes"], item["qdiscs"][0]["backlog"]) for item in (before, after))
                    offered = after["offered"][1] - before["offered"][0]
                    self.assertGreaterEqual(offered + netns.FRAME, done - begun + left - held)
                    self.assertLessEqual(after["qdiscs"][2]["backlog"], limit)
        # Offering twice the rate must fill the queue somewhere, or nothing tested its bound.
        self.assertGreater(dropped, CASES // 4)

    def test_step_in_place(self):
        """The step changes only the rate, while the same queue keeps what it held."""
        held = 0
        for context, case, result in self.each("staged"):
            with context:
                before, after = (result["readings"][result["step_at"] - offset]["qdiscs"] for offset in (1, 0))
                self.assertEqual(before[2]["options"]["rate"] * 8, case["config"]["rate"]["bits_per_second"])
                self.assertEqual(after[2]["options"]["rate"] * 8, case["step"])
                self.assertEqual([queue["options"] for queue in before[:2]], [queue["options"] for queue in after[:2]])
                # A new queue would restart its counters from nothing.
                self.assertGreaterEqual(after[2]["packets"], before[2]["packets"])
                held += before[2]["packets"] > 0 and before[2]["backlog"] > 0
        self.assertGreater(held, 0)

    def test_packet_queue_step_in_place(self):
        """A Voice blackout loses all that follows it, and nothing that was already queued."""
        held = 0
        for context, case, result in self.each("flat"):
            with context:
                (_, before), (_, after) = result["before"], result["after"]
                self.assertEqual([before[key] for key in ("kind", "handle", "parent")], [after[key] for key in ("kind", "handle", "parent")])
                rate = case["config"]["rate"]
                for queue, bits_per_second in ((before, rate["bits_per_second"]), (after, case["step"])):
                    self.check_netem(queue["options"], case)
                    self.assertEqual(queue["options"]["rate"]["rate"] * 8, bits_per_second)
                    bound = round(bits_per_second * netns.duration(rate["queue"]) / 8 / netns.PACKET)
                    self.assertEqual(queue["options"]["limit"], max(1, bound, math.ceil(rate["burst"] / netns.PACKET)))
                self.assertEqual(after["options"]["loss-random"]["loss"], 1)
                held += before["qlen"] > 0
                for key in ("bytes", "packets", "drops"):
                    self.assertGreaterEqual(after[key], before[key])
                self.assertEqual(before["packets"] + before["qlen"], after["packets"] + after["qlen"])
                self.assertEqual(len(result["got"]), after["packets"] + after["qlen"])
                self.assertLess(max(result["got"]), result["first"])
        # A paused process may let a short queue drain before the change.
        self.assertGreater(held, 0)


if __name__ == "__main__":
    main()
