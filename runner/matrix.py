"""The complete A/V matrix and its epoch-locked shaper inputs."""

import json
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

import tomli_w

ROOT = Path(__file__).resolve().parents[1]
POLICY = tomllib.loads((ROOT / "profiles/epoch-1/policy.toml").read_text())
MOQ_REV = json.loads((ROOT / "flake.lock").read_text())["nodes"]["moq"]["locked"]["rev"]
SEEDS = (1, 2, 3)
GROUPS = {
    "bufferbloat": ("clean", "cellular-step", "cellular-bursty", "cellular-deep", "av-bloat", "av-staircase"),
    "livetok-parity": ("3g", "lossy-wifi", "low-bw", "bw-drop"),
}


@dataclass(frozen=True)
class Row:
    """Expected runtime observations for one adapter executable."""

    transport: Literal["quic", "webtransport", "webrtc-udp"]
    topology: Literal["direct", "direct-browser-server", "relay", "p2p", "sfu"]
    components: tuple[str, ...]


ROWS = {
    "moq-native-direct": Row("quic", "direct", ("moq",)),
    "moq-native-relay": Row("quic", "relay", ("moq", "moq-relay")),
    "moq-js-direct": Row("webtransport", "direct-browser-server", ("moq", "chromium")),
    "moq-js-relay": Row("webtransport", "relay", ("moq", "moq-relay", "chromium")),
    "webrtc-chrome-p2p": Row("webrtc-udp", "p2p", ("chromium",)),
    "webrtc-pion-p2p": Row("webrtc-udp", "p2p", ("pion",)),
    "webrtc-str0m-p2p": Row("webrtc-udp", "p2p", ("str0m",)),
    "webrtc-livekit-sfu": Row("webrtc-udp", "sfu", ("chromium", "livekit")),
    "webrtc-mediasoup-sfu": Row("webrtc-udp", "sfu", ("chromium", "mediasoup")),
}


@dataclass(frozen=True)
class Cell:
    """A mode names the client on the shaped leg, even for Clean."""

    adapter: str
    group: str
    scenario: str
    mode: Literal["sender", "receiver"]

    @property
    def direction(self):
        return "up" if self.mode == "sender" else "down"

    @property
    def path(self):
        return Path(self.adapter, self.group, self.scenario, self.mode)

    def profile(self, seed: int) -> str:
        """Mirror the complete link and shift every step past the warmup."""
        path = ROOT / "profiles" / "epoch-1" / self.group / f"{self.scenario}.toml"
        data = tomllib.loads(path.read_text())
        if self.scenario != "clean" and "rate" not in data[self.direction]:
            data["up"], data["down"] = data["down"], data["up"]
        data["seed"] = seed
        # Profiles time steps from the scored window. The shaper counts from its own start.
        for direction in ("up", "down"):
            for step in data.get(direction, {}).get("steps", ()):
                step["at"] = f"{POLICY['warmup_s'] + int(step['at'].removesuffix('s'))}s"
        return tomli_w.dumps(data)


def matrix():
    """Gate all rows before impairment, including both browser/server roles."""
    for group, scenarios in GROUPS.items():
        for scenario in scenarios:
            for adapter in ROWS:
                yield Cell(adapter, group, scenario, "sender")
                if scenario != "clean" or adapter == "moq-js-direct":
                    yield Cell(adapter, group, scenario, "receiver")
