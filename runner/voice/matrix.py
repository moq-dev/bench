"""Epoch-locked Voice AI matrix."""

from __future__ import annotations

import tomllib
from dataclasses import dataclass
from pathlib import Path

import tomli_w

from grader.stamp import VOICE_ROLES

ROOT = Path(__file__).resolve().parents[2]
POLICY = tomllib.loads((ROOT / "profiles" / "voice-epoch-1" / "policy.toml").read_text())
VOICE_EPOCH = POLICY["epoch"]
AEC = POLICY["scenarios"]["aec"]
AEC_KEYS = ("rir_asset_id", "acoustic_delay_ms", "far_lead_ms", "enr_db")
VOICE_SEEDS = tuple(POLICY["seeds"])
VOICE_DEFAULT_MIN_LATENCY_MS = POLICY["default_min_latency_ms"]
VOICE_DEFAULT_LATENCY_MS = POLICY["default_max_latency_ms"]
TTS_SPEED = POLICY["tts_speed"]
# Transport, codec, topology, and who adds the caller's speaker delay: the runner, or the browser that
# plays the reply.
VOICE_ADAPTERS = {
    "ws-opus": ("websocket", "opus", "direct", "runner"),
    "ws-pcm16": ("websocket", "pcm16", "direct", "runner"),
    "moq-native-direct": ("quic", "opus", "direct", "runner"),
    "moq-native-relay": ("quic", "opus", "relay", "runner"),
    "moq-js-direct": ("webtransport", "opus", "direct-browser-server", "browser"),
    "moq-js-relay": ("webtransport", "opus", "relay", "browser"),
    "webrtc-chrome-default": ("webrtc-udp", "opus", "p2p", "browser"),
    "webrtc-chrome-tuned": ("webrtc-udp", "opus", "p2p", "browser"),
    "webrtc-livekit-sfu": ("webrtc-udp", "opus", "sfu", "browser"),
    "webrtc-pion-p2p": ("webrtc-udp", "opus", "p2p", "runner"),
}
# Browser rows play into the simulated room. MoQ JS cancels nothing yet, so it is the
# uncancelled baseline. The other rows have neither a room nor a canceller.
AEC_ROWS = frozenset(name for name, (*_, presentation) in VOICE_ADAPTERS.items() if presentation == "browser")
# Stacks without a true skip ceiling on uplink dropouts (Chromium's jitterBufferTarget is a floor,
# TCP delivers every byte in order, and Pion has no NACK/FEC/RED so a blackout leaves no burst to cap)
# run each dropout once instead of repeating across max_latency_ms sweeps.
UNBUDGETED = frozenset({
    "ws-opus", "ws-pcm16", "webrtc-chrome-default", "webrtc-chrome-tuned", "webrtc-livekit-sfu", "webrtc-pion-p2p",
})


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
        return VOICE_ADAPTERS[self.adapter][1]

    def profile_text(self, seed: int) -> str:
        if seed not in VOICE_SEEDS:
            raise ValueError("unsupported Voice deterministic seed")
        policy = scenario_policy(self.profile)
        direction = policy["direction"]
        links = {way: policy[way] for way in ("up", "down")}
        if steps := _steps(policy):
            links[direction] = {**links[direction], "steps": steps}
            if "blackout_ms" in policy:
                reverse = "down" if direction == "up" else "up"
                links[reverse] = {**links[reverse], "steps": [
                    dict(at=step["at"], loss=step["loss"]) for step in steps]}
        aec = {key: policy[key] for key in AEC_KEYS if key in policy}
        return tomli_w.dumps({"name": self.profile, "seed": seed, "shared": True, **aec, **links})


def _steps(policy: dict) -> list[dict]:
    """Time the impaired link's changes from the scenario's own keys, unless it lists them."""
    link = policy[policy["direction"]]
    derived = []
    if "blackout_ms" in policy:
        start = policy["start_ms"] if "start_ms" in policy else policy["after_ttfa_ms"]
        rate = link["rate"]["bits_per_second"]
        derived = [{"at": f"{at / 1000:g}s", "bits_per_second": rate, "loss": loss}
                   for at, loss in ((start, 1.0), (start + policy["blackout_ms"], 0.0))]
    elif "rebind_ms" in policy:
        derived = [{"at": f"{policy['rebind_ms'] / 1000:g}s", "rebind": True}]
    if derived and "steps" in link:
        raise ValueError("Voice scenario both lists and derives its steps")
    return derived or link.get("steps", [])


def voice_profiles() -> tuple[str, ...]:
    return ("clean", *(name for name in sorted(POLICY["scenarios"]) if name != "clean"))


def scenario_policy(name: str) -> dict:
    """Return the epoch-locked metadata for a Voice scenario."""
    try:
        return dict(POLICY["scenarios"][name])
    except KeyError as error:
        raise ValueError(f"unknown Voice scenario {name}") from error


def min_latency_budget(scenario: dict, fallback: int = VOICE_DEFAULT_MIN_LATENCY_MS) -> int:
    """Select the scenario's playout floor in ms, identical for every adapter."""
    value = scenario.get("min_latency_ms", fallback)
    if type(value) is not int or value < 0:
        raise ValueError("Voice min_latency_ms must be a non-negative integer")
    return value


def latency_budget(scenario: dict, fallback: int = VOICE_DEFAULT_LATENCY_MS) -> int:
    """Select the scenario's epoch ceiling, identical for every adapter."""
    value = scenario.get("max_latency_ms", fallback)
    if type(value) is not int or value <= 0:
        raise ValueError("Voice max_latency_ms must be a positive integer")
    return value


def validate_profiles() -> None:
    """Reject a policy that names no pinned corpus asset, or that measures one scenario twice."""
    for key, role in (("uplink_asset_id", "caller_prompt"), ("downlink_asset_id", "downlink_reply")):
        if VOICE_ROLES.get(POLICY.get(key), (None,))[0] != role:
            raise ValueError(f"Voice policy {key} is not a {role} corpus asset")
    if VOICE_ROLES.get(AEC.get("rir_asset_id"), (None,))[0] != "rir":
        raise ValueError("Voice AEC RIR is not a pinned corpus asset")
    if any(type(AEC[key]) is not int or AEC[key] < 0 for key in ("acoustic_delay_ms", "far_lead_ms")) or type(AEC["enr_db"]) not in (int, float):
        raise ValueError("invalid locked Voice AEC parameters")
    if type(POLICY.get("tts_speed")) not in (int, float) or not POLICY["tts_speed"] > 1:
        raise ValueError("Voice tts_speed must outrun real time")
    tests = []
    for name in voice_profiles():
        policy = scenario_policy(name)
        test = (policy["up"], policy["down"], _steps(policy), policy["direction"], policy["kind"] == "aec", latency_budget(policy))
        if test in tests:
            raise ValueError(f"Voice scenario repeats another: {name}")
        tests.append(test)


validate_profiles()


def voice_matrix():
    """Yield the complete adapter/profile matrix in deterministic order."""
    for profile in voice_profiles():
        for adapter in VOICE_ADAPTERS:
            kind = scenario_policy(profile)["kind"]
            if kind == "aec" and adapter not in AEC_ROWS or kind == "uplink-pareto" and adapter in UNBUDGETED:
                continue
            yield VoiceCell(adapter, profile)
