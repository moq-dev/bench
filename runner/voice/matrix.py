"""Epoch-locked Voice AI matrix."""

from __future__ import annotations

import tomllib
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
VOICE_EPOCH = 1
VOICE_SCHEMA_VERSION = 2
POLICY = tomllib.loads((ROOT / "profiles" / "voice-epoch-1" / "policy.toml").read_text())
VOICE_SEEDS = tuple(POLICY["seeds"])
VOICE_ADAPTERS = {
    "ws-opus": ("websocket", "ws-opus", "direct"),
    "ws-pcm16": ("websocket", "ws-pcm16", "direct"),
    "moq-native-direct": ("quic", "ws-opus", "direct"),
    "moq-native-relay": ("quic", "ws-opus", "relay"),
    "moq-js-direct": ("webtransport", "ws-opus", "direct-browser-server"),
    "moq-js-relay": ("webtransport", "ws-opus", "relay"),
    "webrtc-chrome-p2p": ("webrtc-udp", "ws-opus", "p2p"),
    "webrtc-pion-p2p": ("webrtc-udp", "ws-opus", "p2p"),
    "webrtc-str0m-p2p": ("webrtc-udp", "ws-opus", "p2p"),
    "webrtc-livekit-sfu": ("webrtc-udp", "ws-opus", "sfu"),
    "webrtc-mediasoup-sfu": ("webrtc-udp", "ws-opus", "sfu"),
}


@dataclass(frozen=True)
class VoiceCell:
    adapter: str
    profile: str
    mode: str = "sender"

    @property
    def path(self):
        return Path(self.adapter, self.profile, self.mode)

    @property
    def codec(self):
        return self.adapter

    def profile_text(self, seed: int) -> str:
        if seed not in VOICE_SEEDS:
            raise ValueError("unsupported Voice deterministic seed")
        path = ROOT / "profiles" / "voice-epoch-1" / _profile_path(self.profile)
        # Keep TOML serialization dependency-free and preserve the profile as an
        # immutable input. The runner's shaper accepts the original syntax.
        lines = path.read_text().splitlines()
        for index, line in enumerate(lines):
            if line.startswith("seed ="):
                lines[index] = f"seed = {seed}"
                break
        else:
            lines.insert(0, f"seed = {seed}")
        return "\n".join(lines) + "\n"


def _profile_path(name: str) -> Path:
    candidates = ([Path("clean.toml")] if name == "clean" else []) + [Path("uplink") / f"{name}.toml", Path("downlink") / f"{name}.toml",
                  Path("network") / f"{name}.toml", Path("baseline") / f"{name}.toml"]
    for candidate in candidates:
        if (ROOT / "profiles" / "voice-epoch-1" / candidate).is_file():
            return candidate
    raise FileNotFoundError(f"unknown Voice profile {name}")


def voice_profiles() -> tuple[str, ...]:
    return tuple(sorted(POLICY["scenarios"]))


def scenario_policy(name: str) -> dict:
    """Return the epoch-locked metadata for a Voice scenario."""
    try:
        return dict(POLICY["scenarios"][name])
    except KeyError as error:
        raise ValueError(f"unknown Voice scenario {name}") from error


def voice_matrix():
    """Yield the complete adapter/profile matrix in deterministic order."""
    for profile in voice_profiles():
        for adapter in VOICE_ADAPTERS:
            yield VoiceCell(adapter, profile)
