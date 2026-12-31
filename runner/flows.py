"""Split netns flows helpers."""

import ctypes
import re
import select
import socket
import struct
import subprocess
import threading
from contextlib import ExitStack, contextmanager
from pathlib import Path

from .netns import (CROSS_TRAFFIC_PORT, CROSS_TRAFFIC_SOURCE_PORT, ETHERNET, IMPAIRED_IP, MAX_CROSS_TRAFFIC_FLOWS, PEER_IP, REBOUND_IP, mismatch, reject_cross_traffic_port)

def protocol(transport):
    """L4 expected on the impaired media leg, irrespective of signaling."""
    if transport in {"quic", "webtransport", "webrtc-udp"}:
        return "udp"
    if transport in {"websocket", "websocket-tcp", "hls-tcp", "ll-hls-tcp"}:
        return "tcp"
    raise ValueError(f"unknown media transport {transport}")
def established(namespace=None):
    """Read SOCK_DIAG via iproute2. Keep both ports, including on IPv4-mapped sockets."""
    args = ["-N", namespace] if namespace else []
    rows = subprocess.check_output(["ss", *args, "-Hnt", "state", "established"], text=True)
    return {tuple(row.replace("[::ffff:", "").replace("]", "").split()[-2:]) for row in rows.splitlines()}
def packet_flow(packet):
    """Decode only the network and transport headers of one cooked IPv4 packet."""
    if len(packet) < 20:
        raise ValueError("truncated IPv4 header")
    header = (packet[0] & 15) * 4
    if packet[0] >> 4 != 4 or header < 20 or len(packet) < header + 8:
        raise ValueError("invalid IPv4 header")
    length, _, flags = struct.unpack_from("!HHH", packet, 2)
    if flags & 0x3fff:
        raise ValueError("fragmented media packet")
    if packet[9] == socket.IPPROTO_TCP:
        if len(packet) < header + 20:
            raise ValueError("truncated TCP header")
        offset = (packet[header + 12] >> 4) * 4
        if offset < 20 or length < header + offset:
            raise ValueError("invalid TCP header")
        if length == header + offset:
            return None  # A SYN, ACK or refused connection carries no stream data.
        proto = "tcp"
    elif packet[9] == socket.IPPROTO_UDP:
        size, = struct.unpack_from("!H", packet, header + 4)
        if size < 8 or size + header != length:
            raise ValueError("invalid UDP length")
        proto = "udp"
    elif packet[9] in {socket.IPPROTO_ICMP, socket.IPPROTO_IGMP}:
        return None  # port unreachable during teardown or multicast membership
    else:
        raise ValueError(f"unexpected IP protocol {packet[9]}")
    src, dst = struct.unpack_from("!HH", packet, header)
    return (proto, socket.inet_ntoa(packet[12:16]), src, socket.inet_ntoa(packet[16:20]), dst, length + ETHERNET)
def exclude_page_socket(tap, port):
    """Keep the two loopback copies of every raw Chromium frame out of the receive queue."""
    # Linux classic socket filter, linux/filter.h. The cooked tap starts at IPv4.
    # Any failed comparison accepts the packet for full validation by record().
    absolute_word, absolute_half, absolute_byte = 0x20, 0x28, 0x30
    equal, any_bits, ret = 0x15, 0x45, 0x06
    tests = [
        (absolute_word, 0xfffff008, socket.if_nametoindex("lo")),  # SKF_AD_IFINDEX
        (absolute_word, 0xfffff000, 0x0800),  # SKF_AD_PROTOCOL
        (absolute_byte, 0, 0x45),  # IPv4 without options
        (absolute_byte, 9, socket.IPPROTO_TCP),
        (absolute_word, 12, 0x7f000001),
        (absolute_word, 16, 0x7f000001),
    ]
    instructions = []
    for op, offset, expected in tests:
        instructions.append((op, 0, 0, offset))
        instructions.append((equal, 0, 2 * len(tests) + 6 - len(instructions), expected))
    instructions.extend([
        (absolute_half, 0, 0, 6), (any_bits, 5, 0, 0x3fff),  # fragments must fail validation
        (absolute_half, 0, 0, 20), (equal, 2, 0, port),
        (absolute_half, 0, 0, 22), (equal, 0, 1, port),
        (ret, 0, 0, 0), (ret, 0, 0, 120),
    ])
    code = ctypes.create_string_buffer(b"".join(struct.pack("=HBBI", *row) for row in instructions))
    tap.setsockopt(socket.SOL_SOCKET, 26, struct.pack("@HP", len(instructions), ctypes.addressof(code)))  # SO_ATTACH_FILTER
class FlowObserver:
    """Observe traffic in the impaired namespace only, after egress netem and on arrival.

    ETH_P_ALL sees outgoing packets as well as incoming ones. Do not bind to just
    the expected veth: off-interface traffic must be visible too. No payload is saved.
    """

    def __init__(self, link, namespace, transport, *, browser=False, report=False, proxy=False,
                 cross_traffic=False, cross_traffic_flows=None):
        self.link, self.namespace = link, namespace
        self.protocol = protocol(transport)
        self.controls = set()
        self.environment = {}
        # Dedicated in-namespace services, fixed by the runner, never by a manifest.
        if browser:
            self.controls.add(("tcp", 8000))
            self.environment["BENCH_PAGE_PORT"] = "8000"
        if report:
            self.controls.add(("udp", 4444))
            self.environment["BENCH_REPORT_PORT"] = "4444"
        if proxy:
            self.controls.add(("tcp", 7880))
        self.signaling = None
        self.rotating = False
        self.cross_traffic = cross_traffic
        if cross_traffic and (type(cross_traffic_flows) is not int or not 1 <= cross_traffic_flows <= MAX_CROSS_TRAFFIC_FLOWS):
            raise ValueError("cross_traffic_flows is required and must match the configured runner flows")
        self.cross_traffic_flows = cross_traffic_flows or 0
        self.flows = {}
        self.error = None

    def record(self, packet, address):
        interface, ethertype, kind = address[:3]
        if ethertype == 0x0806:  # ARP
            return
        if ethertype != 0x0800:
            raise ValueError(f"unexpected EtherType {ethertype:#x} on {interface}")
        flow = packet_flow(packet)
        if flow is None:
            return
        proto, src, sport, dst, dport, size = flow
        if interface != self.link:
            if (interface == "lo" and src == dst == "127.0.0.1"
                    and ((proto, sport) in self.controls or (proto, dport) in self.controls)):
                return
            raise ValueError(f"off-veth {proto} on {interface}: {src}:{sport} -> {dst}:{dport}")
        up = kind == socket.PACKET_OUTGOING
        if not up:
            src, sport, dst, dport = dst, dport, src, sport
        local, remote = f"{src}:{sport}", f"{dst}:{dport}"
        if self.cross_traffic and proto == "tcp" and (
                (dport == CROSS_TRAFFIC_PORT and CROSS_TRAFFIC_SOURCE_PORT <= sport < CROSS_TRAFFIC_SOURCE_PORT + self.cross_traffic_flows)
                or (sport == CROSS_TRAFFIC_PORT and CROSS_TRAFFIC_SOURCE_PORT <= dport < CROSS_TRAFFIC_SOURCE_PORT + self.cross_traffic_flows)):
            return
        if proto == "tcp" and (sport == CROSS_TRAFFIC_PORT or dport == CROSS_TRAFFIC_PORT):
            raise ValueError(f"unowned cross-traffic port {local} -> {remote}")
        if dst != PEER_IP or not (src == IMPAIRED_IP or self.rotating and src == REBOUND_IP):
            raise ValueError(f"unexpected {proto} veth route {local} to {remote}")
        if proto == "tcp" and remote == self.signaling:
            return  # Voice WebRTC's HTTP signaling shares the impaired path.
        if proto != self.protocol:
            raise mismatch("protocol", self.protocol, proto, "unexpected media protocol")
        pair = local, remote
        if pair not in self.flows:
            self.flows[pair] = dict(local=local, remote=remote, protocol=proto, interface=interface, up=0, down=0)
        seen = self.flows[pair]
        seen["up" if up else "down"] += size
        if proto == "tcp" and "established" not in seen:
            if pair in established() and (remote, local) in established(self.namespace):
                seen["established"] = True

    def read(self, tap, stop):
        try:
            while True:
                ready, _, _ = select.select([tap, stop], [], [])
                if tap not in ready:
                    return
                # Maximum IPv4 and TCP headers are each 60 bytes.
                self.record(*tap.recvfrom(120))
        except Exception as error:
            self.error = error

    @contextmanager
    def observe(self):
        with (socket.socket(socket.AF_PACKET, socket.SOCK_DGRAM, socket.htons(3)) as tap,
              ExitStack() as stack):
            if "BENCH_PAGE_PORT" in self.environment:
                exclude_page_socket(tap, int(self.environment["BENCH_PAGE_PORT"]))
            tap.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, int(Path("/proc/sys/net/core/rmem_max").read_text()))
            stop, wake = socket.socketpair()
            stack.callback(stop.close)
            stack.callback(wake.close)
            worker = threading.Thread(target=self.read, args=(tap, stop))
            worker.start()
            try:
                yield
            finally:
                wake.close()
                worker.join()
            if self.error:
                raise self.error
            # linux/if_packet.h SOL_PACKET, PACKET_STATISTICS, struct tpacket_stats
            _, dropped = struct.unpack("=II", tap.getsockopt(263, 6, 8))
            if dropped:
                raise ValueError(f"lost {dropped} packets from flow observer")

    def evidence(self):
        return list(self.flows.values())
def media_flows(flows, transport, interface, *, rebind=False, restart=False):
    """Recheck recorded flows at capture, resume and publication. Ignore unanswered probes."""
    if not isinstance(flows, list) or not flows:
        raise ValueError("missing kernel media flows")
    paths = []
    unique = set()
    for flow in flows:
        if not isinstance(flow, dict) or flow.get("protocol") != protocol(transport) or flow.get("interface") != interface:
            raise ValueError(f"wrong media protocol or interface: {flow}")
        for key, ips in (("local", (IMPAIRED_IP, REBOUND_IP) if rebind else (IMPAIRED_IP,)), ("remote", (PEER_IP,))):
            ip, _, port = str(flow.get(key)).partition(":")
            if ip not in ips or not re.fullmatch("[1-9][0-9]{0,4}", port) or int(port) > 65535:
                raise ValueError(f"invalid veth {key} endpoint: {flow}")
        reject_cross_traffic_port(flow["local"], "media local endpoint")
        reject_cross_traffic_port(flow["remote"], "media remote endpoint")
        pair = flow["local"], flow["remote"]
        if pair in unique or any(type(flow.get(way)) is not int or flow[way] < 0 for way in ("up", "down")):
            raise ValueError(f"invalid kernel flow: {flow}")
        unique.add(pair)
        if flow["up"] and flow["down"]:
            if flow["protocol"] == "tcp" and flow.get("established") is not True:
                raise ValueError(f"TCP tuple not established in both namespaces: {pair}")
            paths.append(flow)
    if not paths or not paths[0]["local"].startswith(IMPAIRED_IP + ":"):
        raise ValueError("no initial bidirectional impaired media flow")
    if not restart and any(flow["remote"] != paths[0]["remote"] for flow in flows):
        raise ValueError("traffic outside the media endpoint")
    return paths
def primary_flow(paths, direction):
    """A parallel QUIC dial can exchange handshakes without carrying the media."""
    largest = max(path[direction] for path in paths)
    selected = [path for path in paths if path[direction] == largest]
    if len(selected) != 1:
        raise ValueError("ambiguous media flow")
    return selected[0]
def flow_pair(flow):
    return {key: flow[key] for key in ("local", "remote")}
def check_pair(observed, pair):
    """A stack may know only its dial target. Every address it supplies must match."""
    if not isinstance(observed, dict) or observed.get("remote") != pair["remote"] or observed.get("local", pair["local"]) != pair["local"]:
        raise mismatch("hop", pair, observed, "stack and kernel disagree on the media hop")

