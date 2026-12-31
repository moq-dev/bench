"""The complete A/V matrix and its epoch-locked impairment inputs."""

import copy
import json
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, NamedTuple

import tomli_w

from .common import MOQ_REV, POLICY, ROOT, SEEDS
from grader.av import registry
PRESETS = POLICY["presets"]
SCENARIO_PRESET = POLICY.get("scenario_preset", {})
SCENARIOS = tomllib.loads((ROOT / registry.SELECTED.policy).with_name("scenarios.toml").read_text())["scenarios"]
if SCENARIOS.keys() != POLICY["duration_s"].keys() or not SCENARIO_PRESET.keys() <= SCENARIOS.keys():
    raise ValueError("A/V scenarios and policy disagree")
GROUPS: dict[str, tuple[str, ...]] = {}
for name, scenario in SCENARIOS.items():
    group = scenario["group"]
    GROUPS[group] = (*GROUPS.get(group, ()), name)


def scenario_budget(scenario: str) -> tuple[int | None, int | None]:
    """Return the policy's (min_latency_ms, max_latency_ms) for a scenario, if preset."""
    name = SCENARIO_PRESET.get(scenario)
    if not name:
        return None, None
    preset = PRESETS[name]
    return preset.get("min_latency_ms"), preset.get("max_latency_ms")


# Who adds the display and speaker delay to timestamps.json.
Presentation = Literal["runner", "browser"]
Mode = Literal["sender", "receiver"]
Transport = Literal["quic", "webtransport", "websocket-tcp", "hls-tcp", "ll-hls-tcp", "webrtc-udp"]
Topology = Literal["direct", "direct-browser-server", "relay", "playback-relay", "p2p", "sfu"]


class ByMode(NamedTuple):
    """A row whose receiving end depends on the mode."""

    sender: Presentation
    receiver: Presentation


@dataclass(frozen=True)
class Row:
    """Expected runtime observations for one adapter executable."""

    transport: Transport
    topology: Topology
    impaired_components: tuple[str, ...]
    peer_components: tuple[str, ...]
    presentation: Presentation | ByMode
    receiver_bytes_role: Literal["peer", "impaired"] = "peer"
    can_floor_min: bool = True
    can_cap_max: bool = True
    can_decoupled: bool = True
    supported_scenarios: tuple[str, ...] | None = None
    peer_transport: Transport | None = None
    # Transport and presentation are independent. Canvas capture is explicit.
    canvas: bool = False

    @property
    def components(self):
        return tuple(dict.fromkeys(self.impaired_components + self.peer_components))

    def supports_scenario(self, scenario: str) -> bool:
        # Epoch 2's receiver-only playback arms are added by separate quests.
        # Keep their scenario list coupled to the shared bloat workload so a
        # landing-order merge cannot silently omit tcp-bloat.
        return (self.supported_scenarios is None or scenario in self.supported_scenarios
                or (self.topology == "playback-relay" and scenario == "tcp-bloat"))

    def applied_budget(self, min_ms: int | None, max_ms: int | None):
        """Fixed-delay players can enforce only a pair of equal bounds."""
        if not self.can_decoupled and min_ms != max_ms:
            return None, None
        return min_ms if self.can_floor_min else None, max_ms if self.can_cap_max else None

    def supports_budget(self, min_ms: int | None, max_ms: int | None) -> bool:
        """Whether this row enforces at least one bound of the requested budget."""
        return (min_ms, max_ms) == (None, None) or self.applied_budget(min_ms, max_ms) != (None, None)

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
            case "playback-relay":
                return ("receiver",)
            case "direct-browser-server":
                return ("sender", "receiver")
        raise ValueError(f"unknown topology: {self.topology}")


ROWS = {
    "moq-native-direct": Row("quic", "direct", ("moq",), ("moq",), "runner", can_decoupled=False),
    "moq-native-relay": Row("quic", "relay", ("moq",), ("moq", "moq-relay"), "runner", can_decoupled=False),
    "moq-js-direct": Row("webtransport", "direct-browser-server", ("moq", "chromium"), ("moq",),
                         ByMode(sender="runner", receiver="browser"), canvas=True, can_decoupled=False),
    "moq-js-relay": Row("webtransport", "relay", ("moq", "chromium"), ("moq", "chromium", "moq-relay"),
                        "browser", canvas=True, can_decoupled=False),
    "webrtc-chrome-p2p": Row("webrtc-udp", "p2p", ("chromium",), ("chromium",), "browser", can_cap_max=False),
    # LiveKit exposes egress through the impaired subscriber's RTCP sender reports.
    "webrtc-livekit-sfu": Row("webrtc-udp", "sfu", ("chromium",), ("chromium", "livekit"), "browser",
                              receiver_bytes_role="impaired", can_cap_max=False),
    "webrtc-mediasoup-sfu": Row("webrtc-udp", "sfu", ("chromium", "mediasoup-client"),
                                ("chromium", "mediasoup-client", "mediasoup"), "browser", can_cap_max=False),
}

# Epoch 2 adds a receiver-only arm. Keeping it out of the selected Epoch 1 rows
# leaves the published matrix and its catalog unchanged until the staged epoch is cut over.
if registry.SELECTED.number == 2:
    ROWS["moq-js-ws"] = Row(
        "websocket-tcp", "playback-relay", ("moq", "chromium"),
        ("moq", "moq-relay", "chromium"), "browser", can_decoupled=False,
        supported_scenarios=("clean", "av-bloat", "cellular-step", "tcp-bloat"), peer_transport="webtransport", canvas=True,
    )

@dataclass(frozen=True)
class Cell:
    """A mode names the client on the impaired leg, even for Clean."""

    adapter: str
    group: str
    scenario: str
    mode: Mode
    min_latency_ms: int | None = None
    max_latency_ms: int | None = None

    @property
    def direction(self):
        return "up" if self.mode == "sender" else "down"

    @property
    def latency_budget(self) -> tuple[int | None, int | None]:
        """Return the effective (min_latency_ms, max_latency_ms) requested for this cell."""
        default_min, default_max = scenario_budget(self.scenario)
        return (
            default_min if self.min_latency_ms is None else self.min_latency_ms,
            default_max if self.max_latency_ms is None else self.max_latency_ms,
        )

    @property
    def presentation(self):
        source = ROWS[self.adapter].presentation
        return getattr(source, self.mode) if isinstance(source, ByMode) else source

    @property
    def path(self):
        return Path(self.adapter, self.group, self.scenario, self.mode)

    @property
    def dynamic(self):
        """Whether grading needs a recovery window after a capacity change or bloat."""
        link = self.profile_data(SEEDS[0]).get(self.direction, {})
        steps = link.get("steps", [])
        if link.get("cross_traffic") is not None:
            return True
        if not steps:
            return False
        if (len(steps) != 2 or steps[0]["bits_per_second"] >= link["rate"]["bits_per_second"]
                or steps[1]["bits_per_second"] <= steps[0]["bits_per_second"]):
            raise ValueError(f"unsupported media steps for {self.path}")
        return True

    def profile_data(self, seed: int) -> dict:
        """Mirror the complete link when the original bottleneck points the other way."""
        if self.scenario not in GROUPS.get(self.group, ()):
            raise ValueError(f"unknown A/V scenario {self.group}/{self.scenario}")
        data = copy.deepcopy(SCENARIOS[self.scenario])
        del data["group"]
        name = data.pop("name", self.scenario)
        if self.scenario != "clean" and "rate" not in data[self.direction]:
            data["up"], data["down"] = data["down"], data["up"]
        return dict(name=name, seed=seed, shared=True, **data)

    def profile(self, seed: int) -> str:
        return tomli_w.dumps(self.profile_data(seed))


def matrix():
    """Gate all rows before impairment, including both browser/server roles."""
    for group, scenarios in GROUPS.items():
        for scenario in scenarios:
            budget = scenario_budget(scenario)
            for adapter, row in ROWS.items():
                if not row.supports_scenario(scenario) or not row.supports_budget(*budget):
                    continue
                for mode in row.modes(scenario):
                    yield Cell(adapter, group, scenario, mode)
