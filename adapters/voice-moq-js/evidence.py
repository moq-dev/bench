"""Runtime observations that neither endpoint reports about itself."""

import json
import socket
import struct
import subprocess
import threading
import time
from pathlib import Path

import numpy as np

RATE = 48_000
FRAME = 960


def endpoint(raw):
    """Parse the address format of /proc/net/udp."""
    host, port = raw.split(":")
    return f"{socket.inet_ntoa(struct.pack('=I', int(host, 16)))}:{int(port, 16)}"


def udp_sockets(table):
    """Yield the (local, remote) endpoints in one /proc/net/udp table."""
    for line in table.splitlines()[1:]:
        fields = line.split()
        yield endpoint(fields[1]), endpoint(fields[2])


def bound(ip, deadline_s=10):
    """Return the one UDP endpoint listening on this address."""
    deadline = time.monotonic() + deadline_s
    while time.monotonic() < deadline:
        found = [local for local, _ in udp_sockets(Path("/proc/net/udp").read_text()) if local.startswith(f"{ip}:")]
        if found:
            endpoint_, = found
            return endpoint_
        time.sleep(0.01)
    raise TimeoutError("server did not bind")


def interface(ip):
    """Name the interface that owns an address in this namespace."""
    links = json.loads(subprocess.check_output(["ip", "-j", "addr"]))
    name, = [link["ifname"] for link in links for item in link["addr_info"] if item["local"] == ip]
    return name


class Hops(threading.Thread):
    """Record which local sockets the browser connected to the media endpoint."""

    def __init__(self, remote):
        super().__init__(daemon=True)
        self.remote, self.seen, self.error = remote, [], None
        self._done = threading.Event()

    def run(self):
        try:
            while not self._done.wait(0.02):
                for local, remote in udp_sockets(Path("/proc/net/udp").read_text()):
                    if remote == self.remote and all(local != hop["local"] for hop in self.seen):
                        try:
                            name = interface(local.rpartition(":")[0])
                        except ValueError:
                            continue  # The address rotated away between the two reads.
                        self.seen.append({"local": local, "remote": remote, "interface": name})
        except Exception as error:
            self.error = error

    def finish(self):
        self._done.set()
        self.join()
        if self.error:
            raise self.error
        if not self.seen:
            raise ValueError("no browser socket reached the media endpoint")
        return self.seen


def source(packet, port):
    """Return the sender of an IPv4 UDP packet to this port, or None."""
    if len(packet) < 20 or packet[0] >> 4 != 4 or packet[9] != socket.IPPROTO_UDP:
        return None
    header = (packet[0] & 15) * 4
    if len(packet) < header + 4:
        return None
    sender, target = struct.unpack_from("!HH", packet, header)
    return f"{socket.inet_ntoa(packet[12:16])}:{sender}" if target == port else None


class Peers(threading.Thread):
    """Record each peer address that newly reaches the media port on the veth itself."""

    def __init__(self, ip):
        super().__init__(daemon=True)
        self.history, self.port = [], None
        # SOCK_DGRAM strips the link header. ETH_P_IP selects IPv4.
        self._socket = socket.socket(socket.AF_PACKET, socket.SOCK_DGRAM, socket.htons(0x0800))
        self._socket.bind((interface(ip), 0x0800))
        self._socket.settimeout(0.1)
        self._done = threading.Event()

    def watch(self, port):
        self.port = port
        self.start()

    def run(self):
        while not self._done.is_set():
            try:
                packet, address = self._socket.recvfrom(128)
            except TimeoutError:
                continue
            if address[2] == socket.PACKET_OUTGOING:
                continue
            peer = source(packet, self.port)
            if peer and peer not in self.history:
                self.history.append(peer)

    def finish(self):
        self._done.set()
        self.join()
        self._socket.close()
        if not self.history:
            raise ValueError("no caller reached the media port")
        return self.history


def playout(arrivals):
    """Date each 20 ms packet when the agent hands it to its recognizer.

    Packets go in arrival order and never faster than real time, so a stall delays the rest of
    the turn. The agent has no output device, so nothing else delays them.
    """
    period = FRAME * 1000 / RATE
    blocks, end = [], float("-inf")
    for index, at in enumerate(arrivals):
        # Closer than half a sample is rounding.
        if at - end > 500 / RATE:
            end = at
            blocks.append({"sample": index * FRAME, "capture_ms": end})
        end += period
    return blocks


def receipt_lag(arrivals_ms, timestamps_us):
    """Return how much longer the last packet took than the promptest one, whatever was never sent."""
    transit = [at - stamp / 1000 for at, stamp in zip(arrivals_ms, timestamps_us, strict=True)]
    return transit[-1] - min(transit)


def echo_gain(near, reply, rir, delay_ms, enr_db):
    """Return the room gain that meets the epoch's echo-to-near-end ratio on the reference reply."""
    from grader.voice.rir import convolve_rir, synthesize_echo

    raw = convolve_rir(reply, rir, delay_ms)[:len(reply)]
    peak = int(np.abs(raw).argmax())
    return float(synthesize_echo(reply, rir, delay_ms, near, enr_db)[peak] / raw[peak])
