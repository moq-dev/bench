"""Epoch-locked Voice AI matrix."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Literal

import tomli_w

from grader.stamp import VOICE_ROLES
from grader.voice import registry
from ..common import ROOT, Presentation
from ..netns import duration

POLICY = registry.policy()
VOICE_EPOCH = POLICY["epoch"]
AEC = POLICY["scenarios"]["aec"]
AEC_KEYS = ("rir_asset_id", "acoustic_delay_ms", "far_lead_ms", "enr_db")
VOICE_SEEDS = tuple(POLICY["seeds"])
VOICE_DEFAULT_MIN_LATENCY_MS = POLICY["default_min_latency_ms"]
VOICE_DEFAULT_LATENCY_MS = POLICY["default_max_latency_ms"]
VOICE_SWEPT_LATENCY_MS = tuple(POLICY["swept_max_latency_ms"])
TTS_SPEED = POLICY["tts_speed"]
# The list of per-seed blackout offsets for each impaired direction, from the policy or a scenario's own.
# Epochs before 4 have none.
BLACKOUT_OFFSETS = {"up": "uplink_blackout_start_offsets_ms", "down": "tts_blackout_after_ttfa_offsets_ms"}


@dataclass(frozen=True)
class VoiceRow:
    """One executable's runtime contract and supported playout controls."""

    name: str
    directory: str
    transport: Literal["websocket", "webtransport", "webrtc-udp", "quic"]
    codec: Literal["opus", "pcm16"]
    topology: Literal["direct", "direct-browser-server", "relay", "p2p", "sfu"]
    presentation: Presentation
    caller_components: tuple[str, ...]
    agent_components: tuple[str, ...]
    can_floor_min: bool = False
    can_cap_max: bool = False
    # The agent is a browser too, which hands speech over only as fast as it plays.
    browser_agent: bool = False

    @property
    def executable(self) -> Path:
        return ROOT / "adapters" / f"voice-{self.directory}" / "run"

    @property
    def aec(self) -> bool:
        # Browser callers play into the simulated room, including the uncancelled MoQ JS baseline.
        return self.presentation == "browser"

    @property
    def budgeted(self) -> bool:
        return self.can_cap_max


VOICE_ROWS = {row.name: row for row in (
    VoiceRow("ws-opus", "websocket-tcp", "websocket", "opus", "direct", "runner",
             ("go", "coder-websocket", "libopus"), ("go", "coder-websocket", "libopus")),
    VoiceRow("ws-pcm16", "websocket-tcp", "websocket", "pcm16", "direct", "runner",
             ("go", "coder-websocket"), ("go", "coder-websocket")),
    VoiceRow("moq-native-direct", "moq-native", "quic", "opus", "direct", "runner",
             ("moq",), ("moq",), can_cap_max=True),
    VoiceRow("moq-native-relay", "moq-native", "quic", "opus", "relay", "runner",
             ("moq",), ("moq", "moq-relay"), can_cap_max=True),
    VoiceRow("moq-js-direct", "moq-js", "webtransport", "opus", "direct-browser-server", "browser",
             ("moq", "chromium"), ("moq", "bun", "web-transport"), can_cap_max=True),
    VoiceRow("moq-js-relay", "moq-js", "webtransport", "opus", "relay", "browser",
             ("moq", "chromium"), ("moq", "moq-relay", "bun", "web-transport"), can_cap_max=True),
    VoiceRow("webrtc-chrome-default", "webrtc-chrome", "webrtc-udp", "opus", "p2p", "browser",
             ("chromium",), ("chromium",), browser_agent=True),
    VoiceRow("webrtc-chrome-tuned", "webrtc-chrome", "webrtc-udp", "opus", "p2p", "browser",
             ("chromium",), ("chromium",), can_floor_min=True, browser_agent=True),
    VoiceRow("webrtc-livekit-sfu", "webrtc-livekit", "webrtc-udp", "opus", "sfu", "browser",
             ("chromium",), ("chromium", "livekit"), browser_agent=True),
    # Pion does not impose a playout queue ceiling. It reports a null max budget.
    VoiceRow("webrtc-pion-p2p", "webrtc-pion", "webrtc-udp", "opus", "p2p", "runner",
             ("pion",), ("pion",), can_floor_min=True),
)}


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
        return VOICE_ROWS[self.adapter].codec

    def profile_text(self, seed: int) -> str:
        if seed not in VOICE_SEEDS:
            raise ValueError("unsupported Voice deterministic seed")
        policy = scenario_policy(self.profile)
        direction = policy["direction"]
        links = {way: policy[way] for way in ("up", "down")}
        if steps := impairment_steps(policy, seed):
            links[direction] = {**links[direction], "steps": steps}
            if "blackout_ms" in policy:
                reverse = "down" if direction == "up" else "up"
                links[reverse] = {**links[reverse], "steps": [
                    dict(at=step["at"], loss=step["loss"]) for step in steps]}
        aec = {key: policy[key] for key in AEC_KEYS if key in policy}
        return tomli_w.dumps({"name": self.profile, "seed": seed, "shared": True, **aec, **links})


def impairment_steps(policy: dict, seed: int) -> list[dict]:
    """Time the impaired link's changes from the scenario's own keys, unless it lists them."""
    link = policy[policy["direction"]]
    derived = []
    if "blackout_ms" in policy:
        start = policy["start_ms"] if "start_ms" in policy else policy["after_ttfa_ms"]
        if "start_offsets_ms" in policy:
            start += policy["start_offsets_ms"][VOICE_SEEDS.index(seed)]
        rate = link["rate"]["bits_per_second"]
        derived = [{"at": f"{at / 1000:g}s", "bits_per_second": rate, "loss": loss}
                   for at, loss in ((start, 1.0), (start + policy["blackout_ms"], 0.0))]
    elif "rebind_ms" in policy:
        derived = [{"at": f"{policy['rebind_ms'] / 1000:g}s", "rebind": True}]
    if derived and "steps" in link:
        raise ValueError("Voice scenario both lists and derives its steps")
    return derived or link.get("steps", [])


def _scenarios() -> dict[str, dict]:
    """Repeat every caller test at each swept limit. A limit covers only what the caller says, and aec scores the canceller."""
    found = {}
    for name, policy in POLICY["scenarios"].items():
        if "blackout_ms" in policy and (key := BLACKOUT_OFFSETS[policy["direction"]]) in {**POLICY, **policy}:
            policy = {**policy, "start_offsets_ms": policy.get(key, POLICY.get(key))}
            policy.pop(key, None)
        found[name] = policy
        if policy["direction"] == "up" and policy["kind"] != "aec":
            found.update({f"{name}-max-{limit}": {**policy, "max_latency_ms": limit} for limit in VOICE_SWEPT_LATENCY_MS})
    return found


def voice_profiles() -> tuple[str, ...]:
    return ("clean", *(name for name in sorted(_scenarios()) if name != "clean"))


def scenario_policy(name: str) -> dict:
    """Return the epoch-locked metadata for a Voice scenario."""
    try:
        return dict(_scenarios()[name])
    except KeyError as error:
        raise ValueError(f"unknown Voice scenario {name}") from error


def gated(name: str) -> bool:
    """Say whether a scenario must pass Clean. Epochs 2 and 3 only gated it at the default limit."""
    return name == "clean" or VOICE_EPOCH >= 4 and scenario_policy(name)["kind"] == "clean"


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
    for key in BLACKOUT_OFFSETS.values():
        for name, holder in (("policy", POLICY), *POLICY["scenarios"].items()):
            offsets = holder.get(key)
            if offsets is None:
                continue
            if not isinstance(offsets, list) or any(type(offset) is not int for offset in offsets) or len(offsets) != len(VOICE_SEEDS):
                raise ValueError(f"Voice {name} {key} must give every seed a whole offset")
            # A scenario may hold its seeds together, such as at the very start of a reply.
            if holder is POLICY and len(set(offsets)) != len(offsets):
                raise ValueError(f"Voice policy {key} must give every seed its own offset")
    tests = []
    for name in voice_profiles():
        policy = scenario_policy(name)
        if policy.get("blackout_ms", 1) <= 0:
            raise ValueError(f"Voice scenario blackout_ms must be positive: {name}")
        steps = [impairment_steps(policy, seed) for seed in VOICE_SEEDS]
        if any(duration(step["at"]) < 0 for each in steps for step in each):
            raise ValueError(f"Voice scenario starts before its anchor: {name}")
        test = (policy["up"], policy["down"], steps, policy["direction"], policy["kind"] == "aec", latency_budget(policy))
        if test in tests:
            raise ValueError(f"Voice scenario repeats another: {name}")
        tests.append(test)


validate_profiles()


def voice_matrix():
    """Yield the complete adapter/profile matrix in deterministic order."""
    for profile in voice_profiles():
        policy = scenario_policy(profile)
        for row in VOICE_ROWS.values():
            # A stack that ignores the limit would only repeat its default cell.
            if policy["kind"] == "aec" and not row.aec or "max_latency_ms" in policy and not row.budgeted:
                continue
            yield VoiceCell(row.name, profile)
