"""Epoch-locked Voice AI matrix."""

from __future__ import annotations

import tomllib
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
VOICE_EPOCH = 1
VOICE_SCHEMA_VERSION = 2
VOICE_SEEDS = (1, 2, 3)
VOICE_ADAPTERS = {
    "ws-opus": ("websocket", "opus", "direct"),
    "ws-pcm16": ("websocket", "pcm16", "direct"),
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
        data = tomllib.loads(path.read_text())
        data["seed"] = seed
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
    candidates = [Path("clean.toml"), Path("uplink") / f"{name}.toml", Path("downlink") / f"{name}.toml",
                  Path("network") / f"{name}.toml", Path("baseline") / f"{name}.toml"]
    for candidate in candidates:
        if (ROOT / "profiles" / "voice-epoch-1" / candidate).is_file():
            return candidate
    raise FileNotFoundError(f"unknown Voice profile {name}")


def voice_profiles() -> tuple[str, ...]:
    root = ROOT / "profiles" / "voice-epoch-1"
    return tuple(sorted(path.stem for path in root.rglob("*.toml") if path.name != "policy.toml"))


def voice_matrix():
    """Yield the complete adapter/profile matrix in deterministic order."""
    for profile in voice_profiles():
        for adapter in VOICE_ADAPTERS:
            yield VoiceCell(adapter, profile)
