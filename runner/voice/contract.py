"""Runtime-observed Voice AI adapter contract."""

from __future__ import annotations

import json
import math
import re
import statistics
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from ..matrix import Presentation

# Stacks that cannot enforce a max_latency_ms skip ceiling report null: Chromium's jitterBufferTarget
# is a minimum floor only, and TCP delivers every byte in order.
_UNCAPPED = {"webrtc-livekit-sfu", "webrtc-chrome-default", "webrtc-chrome-tuned", "ws-opus", "ws-pcm16"}
_FLOOR_CAPABLE = {"webrtc-chrome-tuned", "webrtc-pion-p2p"}
_PIN = re.compile(r"(?:v?\d+(?:\.\d+){2,3}(?:[-+][\w.+-]+)?|[0-9a-f]{40})")


@dataclass(frozen=True)
class VoiceAdapter:
    """A supported audio-only adapter row."""

    name: str
    transport: Literal["websocket", "webtransport", "webrtc-udp", "quic"]
    codec: Literal["opus", "pcm16"]
    topology: Literal["direct", "direct-browser-server", "relay", "p2p", "sfu"]
    presentation: Presentation


@dataclass(frozen=True)
class VoiceManifest:
    """Validated observations captured from the live media session."""

    adapter: str
    mode: str
    transport: str
    codec: str
    sample_rate_hz: int
    channels: int
    min_latency_ms: int | None
    max_latency_ms: int | None
    encoded_bytes: dict[str, int]
    versions: dict[str, str]
    hop: dict[str, str]
    raw: dict


def _endpoint(value, *, allow_missing=False):
    if value is None and allow_missing:
        return None
    if not isinstance(value, str) or not re.fullmatch(r"10\.231\.0\.[123]:[1-9][0-9]{0,4}", value):
        raise ValueError("voice media endpoint must be a media-veth address")
    return value


def verify_adapter(path: Path, expected: VoiceAdapter, *, mode: str, max_latency_ms: int,
                   min_latency_ms: int = 0, expected_remote: str | None = None,
                   expected_interface: str | None = None) -> VoiceManifest:
    """Validate runtime observations against the selected row and scenario."""
    data = json.loads(Path(path).read_text())
    if not isinstance(data, dict):
        raise ValueError("adapter manifest must be an object")
    required = {
        "adapter": expected.name, "mode": mode, "transport": expected.transport,
        "codec": expected.codec, "topology": expected.topology,
    }
    for key, value in required.items():
        if data.get(key) != value:
            raise ValueError(f"expected runtime {key}={value}")
    if data.get("negotiated_codec") != expected.codec:
        raise ValueError("codec was not negotiated at runtime")
    sample_rate = data.get("sample_rate_hz")
    channels = data.get("channels")
    if type(sample_rate) is not int or sample_rate != (24_000 if expected.codec == "pcm16" else 48_000):
        raise ValueError("unexpected negotiated sample rate")
    if type(channels) is not int or channels != 1:
        raise ValueError("Voice AI requires mono audio")
    endpoints = (data, data["agent"]) if isinstance(data.get("agent"), dict) else (data,)
    for role in endpoints:
        opus_mode = role.get("opus_mode")
        if "opus_mode" not in role or opus_mode not in (None, "audio", "voip"):
            raise ValueError("invalid or missing opus_mode")
        if expected.codec == "pcm16" and opus_mode is not None:
            raise ValueError("PCM must report null opus_mode")
        if expected.name in ("ws-opus", "webrtc-pion-p2p") and opus_mode is None:
            raise ValueError("libopus application readback required for opus_mode")
        role_min = role.get("min_latency_ms")
        if role_min is not None:
            if type(role_min) is not int or role_min < 0:
                raise ValueError("min_latency_ms must be null or a non-negative integer")
            if role_min > 0 and expected.name not in _FLOOR_CAPABLE:
                raise ValueError(f"{expected.name} cannot enforce a non-zero min_latency_ms floor")
        if min_latency_ms > 0 and expected.name in _FLOOR_CAPABLE:
            if role_min is None or role_min < min_latency_ms:
                raise ValueError("min_latency_ms floor was not observed from the live adapter")
    observed_min = data.get("min_latency_ms")
    observed_latency = data.get("max_latency_ms")
    if expected.name in _UNCAPPED:
        if "max_latency_ms" not in data or observed_latency is not None:
            raise ValueError("an uncapped row must report max_latency_ms as null")
        if expected.transport == "webrtc-udp":
            for role in (data, data.get("agent", {})):
                waits = role.get("buffer_wait_ms")
                if not isinstance(waits, list) or not waits or any(type(v) not in (int, float) or not 0 <= v < math.inf for v in waits):
                    raise ValueError("an uncapped WebRTC row must report the buffer wait of both endpoints")
    elif type(observed_latency) is not int or observed_latency != max_latency_ms or observed_latency < 0:
        raise ValueError("max_latency_ms was not observed from the live adapter")
    encoded = data.get("encoded_bytes")
    if not isinstance(encoded, dict) or any(type(encoded.get(direction)) is not int or encoded[direction] <= 0 for direction in ("up", "down")):
        raise ValueError("runtime encoded byte counters are required in both directions")
    bitrate = data.get("bitrate_bps")
    if type(bitrate) is not int or bitrate <= 0:
        raise ValueError("runtime negotiated bitrate is required")
    for key in ("encoder_backend", "decoder_backend"):
        if not isinstance(data.get(key), str) or not data[key]:
            raise ValueError(f"runtime {key} observation is required")
    if expected.transport == "webrtc-udp":
        sdp = data.get("sdp_features")
        if not isinstance(sdp, dict) or any(type(sdp.get(key)) is not bool for key in ("red", "inband_fec", "dred", "audio_nack")):
            raise ValueError("runtime WebRTC SDP features are required")
        if expected.name == "webrtc-chrome-tuned" and (not sdp["red"] or not sdp["inband_fec"]):
            raise ValueError("tuned Chrome WebRTC requires negotiated RED and in-band FEC")
    if expected.transport == "webtransport":
        withdrawn = data.get("playout", {}).get("speaker_withdrawn_ms")
        if type(withdrawn) not in (int, float) or not 0 <= withdrawn < math.inf:
            raise ValueError("a browser player must report its speaker clock")
        # Chromium played silence for what its late audio thread rendered, which the capture holds as speech.
        if withdrawn:
            raise ValueError(f"the caller's audio thread fell {withdrawn:.0f} ms behind its speaker")
    if "aec_mode" not in data or not isinstance(data["aec_mode"], str) or not data["aec_mode"]:
        raise ValueError("runtime AEC mode is required")
    versions = data.get("versions")
    if not isinstance(versions, dict) or not versions or any(not isinstance(v, str) or not _PIN.fullmatch(v) for v in versions.values()):
        raise ValueError("runtime component pins are required")
    hop = data.get("hop", data.get("ice_pair"))
    if not isinstance(hop, dict) or _endpoint(hop.get("remote")) is None:
        raise ValueError("missing runtime media hop")
    if expected_remote is not None and hop["remote"] != expected_remote:
        raise ValueError("runtime media hop does not match the impairment endpoint")
    _endpoint(hop.get("local"), allow_missing=expected.transport in ("webtransport", "websocket"))
    if data.get("fallback", False) is not False or data.get("renegotiated", False) is not False:
        raise ValueError("Voice adapter fallback or renegotiation invalidates the run")
    interface = data.get("media_interface")
    if not isinstance(interface, str) or not interface.startswith("veth-"):
        raise ValueError("Voice media must bind the dedicated veth interface")
    if expected_interface is not None and interface != expected_interface:
        raise ValueError("runtime media interface does not match the dedicated media leg")
    return VoiceManifest(expected.name, mode, expected.transport, expected.codec, sample_rate, channels,
                         observed_min, observed_latency, {k: int(v) for k, v in encoded.items()}, versions, hop, data)


# The synthesizer hands speech over in the 20 ms frames every row sends.
TTS_CHUNK_MS = 20
# The grader allows the same runtimes this much to keep the locked AEC lead. A wrong speed
# drifts past it, while a busy host's stall that the synthesizer catches up on does not.
TTS_TOLERANCE_MS = 100
# No chunk may stall for as long as the shortest downlink blackout.
TTS_STALL_MS = 500


def verify_synthesis(work: Path, *, transport: str, reply_ms: float, speed: float) -> None:
    """Require the agent's observed chunk hand-offs to follow the shared synthesis schedule."""
    handoffs = json.loads((work / "agent.json").read_text()).get("tts_handoff_ms")
    if not isinstance(handoffs, list) or any(type(at) not in (int, float) or not math.isfinite(at) for at in handoffs):
        raise ValueError("agent did not observe its synthesis hand-offs")
    if len(handoffs) != math.ceil(reply_ms / TTS_CHUNK_MS):
        raise ValueError("agent did not synthesize the whole reply")
    events = [json.loads(line) for line in (work / "agent.events.jsonl").read_text().splitlines()]
    first = [event["monotonic_ms"] for event in events if event.get("event") == "first_audio"]
    if len(first) != 1 or abs(first[0] - handoffs[0]) > 1:
        raise ValueError("first_audio is not the first synthesized chunk's hand-off")
    # A WebRTC track takes audio only as it plays, so its chunks may wait for real time.
    slowest = 1 if transport == "webrtc-udp" else speed
    elapsed = [at - handoffs[0] for at in handoffs]
    # Differences of large monotonic floats round.
    if any(at < index * TTS_CHUNK_MS / speed - 0.001 for index, at in enumerate(elapsed)):
        raise ValueError("synthesis outran the shared schedule")
    late = [at - index * TTS_CHUNK_MS / slowest for index, at in enumerate(elapsed)]
    median, worst = statistics.median(late), max(late)
    if median > TTS_TOLERANCE_MS or worst > TTS_STALL_MS:
        raise ValueError(f"synthesis fell behind the shared schedule: {median:.0f} ms at the median chunk, {worst:.0f} ms at worst")


def merge_roles(work: Path, target: str) -> None:
    """Combine observations at the senders, rejecting conflicting session data."""
    caller = json.loads((work / "caller.json").read_text())
    agent = json.loads((work / "agent.json").read_text())
    if caller.get("mode") != "sender" or agent.get("mode") not in ("agent", "receiver"):
        raise ValueError("Voice endpoint roles do not match the runner contract")
    for key in ("adapter", "transport", "negotiated_codec", "sample_rate_hz", "channels", "max_latency_ms"):
        if agent[key] != caller[key]:
            raise ValueError(f"endpoint disagreement on {key}")
    for role, data in (("caller", caller), ("agent", agent)):
        if data.get("fallback", False) is not False or data.get("renegotiated", False) is not False:
            raise ValueError(f"{role} fallback or renegotiation invalidates the run")
        if type(data.get("bitrate_bps")) is not int or data["bitrate_bps"] <= 0:
            raise ValueError(f"{role} runtime negotiated bitrate is required")
        for key in ("encoder_backend", "decoder_backend"):
            if not isinstance(data.get(key), str) or not data[key]:
                raise ValueError(f"{role} runtime {key} observation is required")
    caller_versions = caller.get("versions")
    agent_versions = agent.get("versions")
    if not isinstance(caller_versions, dict) or not isinstance(agent_versions, dict):
        raise ValueError("missing endpoint component pins")
    for name in caller_versions.keys() & agent_versions.keys():
        if caller_versions[name] != agent_versions[name]:
            raise ValueError(f"endpoint disagreement on component pin {name}")
    if agent["local"] != target:
        raise ValueError("agent did not use the negotiated socket")
    caller["encoded_bytes"] = {"up": caller["encoded_bytes"]["up"], "down": agent["encoded_bytes"]["down"]}
    if not caller["versions"] or not agent["versions"]:
        raise ValueError("missing endpoint pins")
    caller["versions"] = {f"{role}.{name}": pin for role, data in (("caller", caller), ("agent", agent))
                          for name, pin in data["versions"].items()}
    caller["agent"] = agent
    (work / "adapter.json").write_text(json.dumps(caller))
    metadata = {}
    for role in ("caller", "agent"):
        values = json.loads((work / f"{role}.metadata.json").read_text())
        if any(key in metadata and metadata[key] != value for key, value in values.items()):
            raise ValueError("conflicting endpoint metadata")
        metadata.update(values)
    (work / "metadata.json").write_text(json.dumps(metadata))
