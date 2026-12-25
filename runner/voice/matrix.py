"""Epoch-locked Voice AI matrix."""

from __future__ import annotations

import tomllib
from dataclasses import dataclass
from pathlib import Path

from grader.stamp import VOICE_ROLES

ROOT = Path(__file__).resolve().parents[2]
POLICY = tomllib.loads((ROOT / "profiles" / "voice-epoch-1" / "policy.toml").read_text())
VOICE_EPOCH = POLICY["epoch"]
AEC = tomllib.loads((ROOT / "profiles" / "voice-epoch-1" / "baseline" / "aec.toml").read_text())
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
        path = ROOT / "profiles" / "voice-epoch-1" / _profile_path(self.profile)
        # Keep TOML serialization dependency-free and preserve the profile as an
        # immutable input. The netem runner accepts the original syntax.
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
    """Reject a profile matrix that cannot be consumed by the netem runner."""
    if AEC.get("name") != "aec" or AEC.get("shared") is not True:
        raise ValueError("invalid locked Voice AEC profile")
    if any(AEC.get(key) != POLICY["scenarios"]["aec"].get(key) for key in AEC_KEYS):
        raise ValueError("Voice AEC profile and epoch policy disagree")
    for key, role in (("uplink_asset_id", "caller_prompt"), ("downlink_asset_id", "downlink_reply")):
        if VOICE_ROLES.get(POLICY.get(key), (None,))[0] != role:
            raise ValueError(f"Voice policy {key} is not a {role} corpus asset")
    if VOICE_ROLES.get(AEC.get("rir_asset_id"), (None,))[0] != "rir":
        raise ValueError("Voice AEC RIR is not a pinned corpus asset")
    if any(type(AEC[key]) is not int or AEC[key] < 0 for key in ("acoustic_delay_ms", "far_lead_ms")) or type(AEC["enr_db"]) not in (int, float):
        raise ValueError("invalid locked Voice AEC parameters")
    if type(POLICY.get("tts_speed")) not in (int, float) or not POLICY["tts_speed"] > 1:
        raise ValueError("Voice tts_speed must outrun real time")
    if set(voice_profiles()) != set(POLICY["scenarios"]):
        raise ValueError("Voice policy and profile matrix disagree")
    tests = {}
    for name in voice_profiles():
        profile = tomllib.loads((ROOT / "profiles" / "voice-epoch-1" / _profile_path(name)).read_text())
        if profile.get("name") != name or profile.get("shared") is not True:
            raise ValueError(f"invalid Voice profile identity: {name}")
        policy = scenario_policy(name)
        test = ({key: value for key, value in profile.items() if key != "name"}, policy["direction"], policy["kind"] == "aec", latency_budget(policy))
        if test in tests.values():
            raise ValueError(f"Voice scenario repeats another: {name}")
        tests[name] = test
        steps = profile.get(policy["direction"], {}).get("steps", [])
        if steps and policy.get("start_ms") is not None:
            if round(float(steps[0]["at"].removesuffix("s")) * 1000) != policy["start_ms"]:
                raise ValueError(f"Voice profile start does not match policy: {name}")
        if len(steps) >= 2 and policy.get("blackout_ms") is not None:
            duration_ms = round((float(steps[-1]["at"].removesuffix("s")) - float(steps[0]["at"].removesuffix("s"))) * 1000)
            if duration_ms != policy["blackout_ms"]:
                raise ValueError(f"Voice profile blackout does not match policy: {name}")
        if steps and policy.get("after_ttfa_ms") is not None:
            if round(float(steps[0]["at"].removesuffix("s")) * 1000) != policy["after_ttfa_ms"]:
                raise ValueError(f"Voice profile TTFA anchor does not match policy: {name}")
        if steps and policy.get("rebind_ms") is not None:
            if round(float(steps[0]["at"].removesuffix("s")) * 1000) != policy["rebind_ms"]:
                raise ValueError(f"Voice profile rebind does not match policy: {name}")
        previous = 0.0
        for step in steps:
            at = step.get("at")
            if not isinstance(at, str) or not at.endswith("s") or float(at[:-1]) <= previous:
                raise ValueError(f"Voice profile steps must increase after startup: {name}")
            previous = float(at[:-1])
        if policy.get("kind") in {"uplink-blackout", "uplink-pareto", "downlink-blackout"}:
            if not steps or steps[0].get("loss") != 1.0:
                raise ValueError(f"Voice blackout must use explicit packet loss: {name}")
            if steps[-1].get("loss") != 0.0:
                raise ValueError(f"Voice blackout must restore packet loss: {name}")


validate_profiles()


def voice_matrix():
    """Yield the complete adapter/profile matrix in deterministic order."""
    for profile in voice_profiles():
        for adapter in VOICE_ADAPTERS:
            kind = scenario_policy(profile)["kind"]
            if kind == "aec" and adapter not in AEC_ROWS or kind == "uplink-pareto" and adapter in UNBUDGETED:
                continue
            yield VoiceCell(adapter, profile)
