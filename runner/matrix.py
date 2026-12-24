"""The complete A/V matrix and its epoch-locked impairment inputs."""

import json
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, NamedTuple

import tomli_w

ROOT = Path(__file__).resolve().parents[1]
POLICY = tomllib.loads((ROOT / "profiles/epoch-1/policy.toml").read_text())
MOQ_REV = json.loads((ROOT / "flake.lock").read_text())["nodes"]["moq"]["locked"]["rev"]
SEEDS = (1, 2, 3)
GROUPS = {
    "bufferbloat": ("clean", "cellular-step", "cellular-deep", "av-bloat"),
    "livetok-parity": ("3g", "lossy-wifi", "low-bw", "bw-drop"),
}


# Who adds the display and speaker delay to timestamps.json. A native player logs when it hands
# media off, so the runner adds the reference device's. A browser times its own output.
Presentation = Literal["runner", "browser"]
Mode = Literal["sender", "receiver"]


class ByMode(NamedTuple):
    """A row whose receiving end depends on the mode."""

    sender: Presentation
    receiver: Presentation


@dataclass(frozen=True)
class Row:
    """Expected runtime observations for one adapter executable."""

    transport: Literal["quic", "webtransport", "webrtc-udp"]
    topology: Literal["direct", "direct-browser-server", "relay", "p2p", "sfu"]
    components: tuple[str, ...]
    presentation: Presentation | ByMode

    def modes(self, scenario: str) -> tuple[Mode, ...]:
        """Which end holds the impaired link.

        The bottleneck always follows the media, so the mode matters only where it moves
        the impaired leg across a server, or swaps two ends that run different programs.
        """
        match self.topology:
            case "direct" | "p2p":
                return ("sender",)
            case "relay" | "sfu":
                return ("sender",) if scenario == "clean" else ("sender", "receiver")
            case "direct-browser-server":
                return ("sender", "receiver")
        raise ValueError(f"unknown topology: {self.topology}")


ROWS = {
    "moq-native-direct": Row("quic", "direct", ("moq",), "runner"),
    "moq-native-relay": Row("quic", "relay", ("moq", "moq-relay"), "runner"),
    "moq-js-direct": Row("webtransport", "direct-browser-server", ("moq", "chromium"),
                         ByMode(sender="runner", receiver="browser")),
    "moq-js-relay": Row("webtransport", "relay", ("moq", "moq-relay", "chromium"), "browser"),
    "webrtc-chrome-p2p": Row("webrtc-udp", "p2p", ("chromium",), "browser"),
    "webrtc-pion-p2p": Row("webrtc-udp", "p2p", ("pion",), "runner"),
    "webrtc-pion-mediasdk-p2p": Row("webrtc-udp", "p2p", ("pion", "media-sdk"), "runner"),
    "webrtc-str0m-p2p": Row("webrtc-udp", "p2p", ("str0m",), "runner"),
    "webrtc-str0m-neteq-p2p": Row("webrtc-udp", "p2p", ("str0m", "neteq"), "runner"),
    "webrtc-livekit-sfu": Row("webrtc-udp", "sfu", ("chromium", "livekit"), "browser"),
    "webrtc-mediasoup-sfu": Row("webrtc-udp", "sfu", ("chromium", "mediasoup"), "browser"),
}


@dataclass(frozen=True)
class Cell:
    """A mode names the client on the impaired leg, even for Clean."""

    adapter: str
    group: str
    scenario: str
    mode: Mode

    @property
    def direction(self):
        return "up" if self.mode == "sender" else "down"

    @property
    def presentation(self):
        source = ROWS[self.adapter].presentation
        return getattr(source, self.mode) if isinstance(source, ByMode) else source

    @property
    def path(self):
        return Path(self.adapter, self.group, self.scenario, self.mode)

    def profile(self, seed: int) -> str:
        """Mirror the complete link when the original bottleneck points the other way."""
        path = ROOT / "profiles" / "epoch-1" / self.group / f"{self.scenario}.toml"
        data = tomllib.loads(path.read_text())
        if self.scenario != "clean" and "rate" not in data[self.direction]:
            data["up"], data["down"] = data["down"], data["up"]
        data["seed"] = seed
        return tomli_w.dumps(data)


def matrix():
    """Gate all rows before impairment, including both browser/server roles."""
    for group, scenarios in GROUPS.items():
        for scenario in scenarios:
            for adapter, row in ROWS.items():
                for mode in row.modes(scenario):
                    yield Cell(adapter, group, scenario, mode)
