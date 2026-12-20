"""A tiny real-socket Voice adapter fixture used only by harness tests."""

from __future__ import annotations

import argparse
import json
import socket
import time
from pathlib import Path


def _endpoint(value: str) -> tuple[str, int]:
    host, separator, port = value.rpartition(":")
    if not separator or not host or not port.isdecimal() or not 0 < int(port) < 65536:
        raise ValueError(f"invalid fixture endpoint: {value}")
    return host, int(port)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scenario", required=True)
    parser.add_argument("--max-latency-ms", required=True, type=int)
    parser.add_argument("--input-dir", required=True, type=Path)
    parser.add_argument("--output-dir", required=True, type=Path)
    parser.add_argument("--impairment-endpoint", required=True)
    parser.add_argument("--manifest-out", required=True, type=Path)
    parser.add_argument("--events-out", required=True, type=Path)
    parser.add_argument("--fixture-transport", choices=("udp", "tcp"), default="udp")
    parser.add_argument("--bind", default="0.0.0.0")
    parser.add_argument("--count", type=int, default=4)
    parser.add_argument("--payload-bytes", type=int, default=1200)
    args = parser.parse_args()
    if args.count <= 0 or args.payload_bytes <= 0 or args.max_latency_ms < 0:
        raise ValueError("invalid fixture arguments")
    target = _endpoint(args.impairment_endpoint)
    args.output_dir.mkdir(parents=True, exist_ok=True)
    args.events_out.parent.mkdir(parents=True, exist_ok=True)
    encoded = {"up": args.count * args.payload_bytes, "down": args.count * args.payload_bytes}
    local = None
    if args.fixture_transport == "udp":
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.bind((args.bind, 0))
        sock.settimeout(10)
        local = f"{sock.getsockname()[0]}:{sock.getsockname()[1]}"
        for _ in range(args.count):
            payload = b"v" * args.payload_bytes
            sock.sendto(payload, target)
            received, _ = sock.recvfrom(args.payload_bytes + 64)
            if received != payload:
                raise ValueError("fixture received a packet with changed payload")
    else:
        sock = socket.create_connection(target, timeout=10)
        local = f"{sock.getsockname()[0]}:{sock.getsockname()[1]}"
        for _ in range(args.count):
            payload = b"v" * args.payload_bytes
            sock.sendall(payload)
            received = bytearray()
            while len(received) < len(payload):
                chunk = sock.recv(len(payload) - len(received))
                if not chunk:
                    raise ValueError("fixture peer closed before echo")
                received.extend(chunk)
            if bytes(received) != payload:
                raise ValueError("fixture received a packet with changed payload")
    sock.close()
    args.manifest_out.parent.mkdir(parents=True, exist_ok=True)
    args.manifest_out.write_text(json.dumps({
        "adapter": "fixture", "mode": "sender", "transport": "udp" if args.fixture_transport == "udp" else "websocket",
        "codec": "ws-opus", "negotiated_codec": "ws-opus", "audio_codec": "opus", "topology": "direct",
        "sample_rate_hz": 48_000, "channels": 1, "max_latency_ms": args.max_latency_ms,
        "encoded_bytes": encoded, "bitrate_bps": 64_000, "versions": {"fixture": "1.0.0"},
        "hop": {"local": local, "remote": args.impairment_endpoint}, "aec_mode": "fixture",
        "media_interface": "veth-fixture", "fallback": False, "renegotiated": False,
    }, sort_keys=True) + "\n")
    args.events_out.write_text(json.dumps({"event": "fixture-complete", "time_ms": time.monotonic_ns() / 1_000_000}) + "\n")


if __name__ == "__main__":
    main()
