"""Runtime-observed Voice AI adapter contract."""

from __future__ import annotations

import json
import math
import os
import re
import statistics
from dataclasses import dataclass
from pathlib import Path

from grader.audio import read_wav
from grader.voice.recovery import graded_outages
from .. import netns, flows, cross_traffic, wire
from ..common import MOQ_REV
from ..netns import IMPAIRED_IP, PEER_IP, REBOUND_IP, mismatch
from ..wire import verify_server
from ..common import PIN
from ..netns import verify_backend
from .matrix import AEC_KEYS, VOICE_EPOCH, VOICE_ROWS, VoiceRow, scenario_policy


def read_file(path: Path, label: str) -> str:
    """Read endpoint evidence only when the adapter published a regular file."""
    if path.is_symlink() or not path.is_file():
        raise ValueError(f"missing or symlinked {label}")
    return path.read_text()


def read_json(path: Path, label: str) -> dict:
    value = json.loads(read_file(path, label))
    if not isinstance(value, dict):
        raise ValueError(f"{label} must be an object")
    return value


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


def _endpoint(value, *, allow_missing=False, field="endpoint"):
    if value is None and allow_missing:
        return None
    if not isinstance(value, str) or not re.fullmatch(r"10\.231\.0\.[123]:[1-9][0-9]{0,4}", value) or int(value.split(":")[1]) > 65535:
        raise mismatch(field, "media-veth address", value, "invalid voice media endpoint")
    return value


def rebound_ms(backend: dict) -> float | None:
    """Use the supervisor's host clock, not the utterance-relative rebind_ms."""
    phases = backend.get("phase_evidence")
    if isinstance(phases, list):
        times = [step.get("rebound_ms") for step in phases if isinstance(step, dict) and step.get("rebind") is True]
        if len(times) == 1:
            return times[0]
    return None


def _expected_moq_revision(diagnostic: bool) -> str:
    """Return the active revision for a Voice runtime manifest."""
    if not diagnostic:
        return MOQ_REV
    return os.environ.get("BENCH_MOQ_REVISION") or MOQ_REV


def _red_media(role, value):
    if not isinstance(value, dict) or value.get("error") or value.get("malformed_packets"):
        raise mismatch(f"{role}.red_media", "valid RED media evidence", value, "invalid RED media")
    for key in ("media_packets", "redundant_packets", "redundant_blocks"):
        if type(value.get(key)) is not int or value[key] <= 0:
            raise mismatch(f"{role}.red_media.{key}", "> 0", value.get(key), "missing RED media")
    # Only media packets count towards the threshold. Probing padding carries no audio.
    redundant = value["redundant_packets"]
    if redundant > value["media_packets"] or redundant > value["redundant_blocks"]:
        raise mismatch(f"{role}.red_media", "consistent packet and block counts", value, "impossible RED counts")
    if 2 * redundant < value["media_packets"]:
        raise mismatch(f"{role}.red_media", "redundancy on half the media packets", value, "insufficient RED media")


# What each endpoint does with the reply, and so can't observe on a call that never got one.
REPLY_CODEC = {"caller": "decoder_backend", "agent": "encoder_backend"}


def _verify_backends(role, data, nonrecovery):
    """Require software codecs. One that never ran has no backend to name, and has to say so."""
    for key in ("encoder_backend", "decoder_backend"):
        idle = nonrecovery and key == REPLY_CODEC[role] and key in data and data[key] is None
        if not idle:
            verify_backend(f"{role}.{key}", data.get(key))


def _signaling(data, media, p2p, rebind_at_ms):
    # P2P serves HTTP and UDP on the same port. LiveKit has a separate WebSocket port.
    target = media if p2p else f"{PEER_IP}:7880"
    if media.split(":")[0] != PEER_IP:
        raise mismatch("signaling", PEER_IP, media, "wrong media peer")
    for role, side in (("caller", data), ("agent", data["agent"])):
        if role == "agent" and not p2p and "signaling" not in side:
            continue
        field = f"{role}.signaling"
        entries = side.get("signaling")
        if not isinstance(entries, list) or not entries:
            raise mismatch(field, "non-empty list", entries, "missing live signaling sockets")
        before = after = False
        for entry in entries:
            if not isinstance(entry, dict) or "local" not in entry:
                raise mismatch(field, "socket observation", entry, "invalid signaling observation")
            local = _endpoint(entry["local"], allow_missing=not p2p and role == "caller", field=f"{field}.local")
            remote = _endpoint(entry.get("remote"), field=f"{field}.remote")
            caller, peer = (local, remote) if role == "caller" else (remote, local)
            ip = caller and caller.split(":")[0]
            if peer != target or (caller and ip not in (IMPAIRED_IP, REBOUND_IP)):
                raise mismatch(field, f"caller veth to {target}", entry, "signaling left the media veth")
            at = entry.get("monotonic_ms")
            if type(at) not in (int, float) or not 0 <= at < math.inf:
                raise mismatch(field, "finite non-negative monotonic_ms", at, "invalid signaling timestamp")
            if rebind_at_ms is not None:
                if p2p and ip == IMPAIRED_IP and at < rebind_at_ms:
                    before = True
                if at >= rebind_at_ms and (not p2p or (before and ip == REBOUND_IP)):
                    after = True
        if rebind_at_ms is not None and not after:
            raise mismatch(field, f"rebind at {rebind_at_ms} ms", entries, "missing post-rebind signaling")


def media_paths(backend, row, policy):
    rebind = policy["kind"] == "nat-rebind"
    paths = flows.media_flows(backend.get("flows"), row.transport, "veth-c", rebind=rebind,
                              restart=rebind and row.topology == "p2p")
    if row.transport != "webtransport":
        return paths
    # Keep all dials in backend.json. Only one carries the call per caller IP.
    by_ip = {}
    for path in paths:
        by_ip.setdefault(path["local"].split(":")[0], []).append(path)
    return [flows.primary_flow(group, policy["direction"]) for group in by_ip.values()]


def check_tcp(data, pairs):
    peers = [pair["local"] for pair in pairs]
    connections = data.get("connections")
    if (not isinstance(connections, list) or any(not isinstance(conn, dict) for conn in connections)
            or [conn.get("local") for conn in connections] != peers or data["agent"]["peer_history"] != peers):
        raise mismatch("connections", peers, connections, "WebSocket history disagrees with kernel")
    last = pairs[-1]
    for role, observed, expected in (("caller", data.get("tcp"), last),
                                     ("agent", data["agent"].get("tcp"), dict(local=last["remote"], remote=last["local"]))):
        # The agent takes its TCP sample when the caller acknowledges the reply.
        if role == "agent" and observed is None and data["encoded_bytes"]["down"] == 0:
            continue
        if not isinstance(observed, dict) or any(observed.get(k) != v for k, v in expected.items()):
            raise mismatch(f"{role}.tcp", expected, observed, "WebSocket tuple disagrees with kernel")
    flows.check_pair(data["hop"], last)


def verify_flows(manifest, backend, row, policy):
    """Bind the merged stack observations to the same kernel receipts on every read."""
    rebind = policy["kind"] == "nat-rebind"
    paths = media_paths(backend, row, policy)
    pairs = [flows.flow_pair(flow) for flow in paths]
    peers = [pair["local"] for pair in pairs]
    data = manifest.raw
    history = data["agent"]["peer_history"]
    if (pairs[0]["remote"] != backend["endpoint"] or flows.flow_pair(manifest.hop) not in pairs or
            history[0] != peers[0] or any(peer not in peers for peer in history)):
        raise mismatch("hop/peer_history", pairs, (manifest.hop, history), "stack and kernel disagree")
    if row.transport == "webtransport" and history != peers:
        raise mismatch("agent.peer_history", peers, history, "incomplete WebTransport peer history")
    if row.transport == "websocket":
        check_tcp(data, pairs)
    targets = {backend["endpoint"]}
    for side, reverse in ((data, False), (data["agent"], True)):
        if reverse and row.topology != "p2p":
            continue  # An SFU's other leg is local to its namespace.
        selected = list(side.get("ice_pairs", []))
        if "ice_pair" in side:
            selected.append(side["ice_pair"])
        if "hop" in side:
            selected.append(side["hop"])
        selected.extend(item.get("pair", item) for item in side.get("hop_history", []))
        for pair in selected:
            local, remote = pair["local"], pair["remote"]
            candidate = dict(local=remote, remote=local) if reverse else dict(local=local, remote=remote)
            if candidate not in pairs:
                raise mismatch("selected pair", pairs, pair, "unobserved stack media route")
            targets.add(candidate["remote"])
    if any(flow["remote"] not in targets for flow in backend["flows"]):
        raise ValueError("traffic outside the selected media endpoints")
    direction = policy["direction"]
    crossed = sum(flow[direction] for flow in paths if flow["local"] in history)
    if 2 * crossed < manifest.encoded_bytes[direction]:
        raise ValueError("byte floor failed for selected Voice flows")
    moved = any(peer.startswith(REBOUND_IP + ":") for peer in peers)
    if backend.get("rebinds") != int(moved) or moved != any(peer.startswith(REBOUND_IP + ":") for peer in history):
        raise ValueError("rebinds disagree with observed caller addresses")
    if rebind:
        step, = [step for step in backend["phase_evidence"] if step.get("rebind") is True]
        if (step.get("addresses") != [REBOUND_IP] or backend.get("rebind_mode") != "veth-address-rotation"
                or not step["timestamp_ms"] <= step["rebound_ms"] or backend.get("rebind_ms") != step["rebound_ms"] - backend["anchor_ms"]):
            raise ValueError("missing kernel evidence of caller address rotation")
        if VOICE_EPOCH >= 4:
            if backend.get("rebind_verified") is not True:
                raise ValueError("unverified caller address rotation")
            verify_detection(backend, data)


def verify_adapter(path: Path, expected: VoiceRow, *, mode: str, max_latency_ms: int,
                   min_latency_ms: int = 0, expected_remote: str | None = None,
                   expected_interface: str | None = None, require_rebind: bool = False,
                   rebind_at_ms: float | None = None, epoch: int = 3,
                   diagnostic: bool = False, scenario_kind: str | None = None,
                   nonrecovery: bool = False) -> VoiceManifest:
    """Validate runtime observations against the selected row and scenario.

    `nonrecovery` is what `grader.voice.recovery.unrecovered` says of the same evidence. The reply then never
    ran, so only what it would have shown may be absent.
    """
    data = read_json(Path(path), "adapter manifest")
    required = {
        "adapter": expected.name, "mode": mode, "transport": expected.transport,
        "codec": expected.codec, "topology": expected.topology,
    }
    for key, value in required.items():
        if data.get(key) != value:
            raise mismatch(key, value, data.get(key), f"expected runtime {key}={value}")
    rate = 24_000 if expected.codec == "pcm16" else 48_000
    if not isinstance(data.get("agent"), dict):
        raise mismatch("agent", "object", data.get("agent", "missing"), "missing agent observations")
    if "synthetic" in data["agent"]:
        raise mismatch("agent.synthetic", "absent", data["agent"]["synthetic"], "synthetic endpoint observation")
    endpoints = (("caller", data), ("agent", data["agent"]))
    verify_server(expected.topology, data["agent"])
    for name, role in endpoints:
        opus_mode = role.get("opus_mode")
        if "opus_mode" not in role or opus_mode not in (None, "audio", "voip"):
            raise mismatch("opus_mode", "null, voip or audio", role.get("opus_mode", "missing"), "invalid Opus mode")
        if expected.codec == "pcm16" and opus_mode is not None:
            raise mismatch("opus_mode", None, opus_mode, "PCM must report null opus_mode")
        if expected.name in ("ws-opus", "webrtc-pion-p2p") and opus_mode is None:
            raise mismatch("opus_mode", "voip or audio", opus_mode, "libopus application readback required")
        _verify_backends(name, role, nonrecovery)
        for key in ("topology", "codec"):
            if role.get(key) != required[key]:
                raise mismatch(f"{name}.{key}", required[key], role.get(key), "endpoint disagreement")
        if "min_latency_ms" not in role:
            raise mismatch(f"{name}.min_latency_ms", "observed floor or null", "missing", "missing playout floor")
        role_min = role["min_latency_ms"]
        if role_min is not None:
            if type(role_min) is not int or role_min < 0:
                raise mismatch(f"{name}.min_latency_ms", "null or non-negative integer", role_min, "invalid floor")
            if role_min > 0 and (not expected.can_floor_min or min_latency_ms == 0):
                raise mismatch(f"{name}.min_latency_ms", "null or 0", role_min, "cannot enforce a non-zero min_latency_ms floor")
        if min_latency_ms > 0 and expected.can_floor_min and role_min != min_latency_ms:
            raise mismatch(f"{name}.min_latency_ms", min_latency_ms, role_min, "min_latency_ms floor was not observed")
    for name, role in endpoints:
        if role.get("negotiated_codec") != expected.codec:
            raise mismatch(f"{name}.negotiated_codec", expected.codec, role.get("negotiated_codec"), "codec was not negotiated at runtime")
        for key, value, reason in (("sample_rate_hz", rate, "unexpected negotiated sample rate"),
                                   ("channels", 1, "Voice AI requires mono audio")):
            if type(role.get(key)) is not int or role[key] != value:
                raise mismatch(f"{name}.{key}", value, role.get(key), reason)
        cap = role.get("max_latency_ms", "missing")
        if not expected.can_cap_max:
            if cap is not None:
                raise mismatch(f"{name}.max_latency_ms", None, cap, "uncapped row requires null")
            if expected.transport == "webrtc-udp" and expected.presentation == "browser":
                waits = role.get("buffer_wait_ms")
                needed = not (nonrecovery and name == "caller")
                if not isinstance(waits, list) or needed and not waits or any(type(v) not in (int, float) or not 0 <= v < math.inf for v in waits):
                    raise mismatch(f"{name}.buffer_wait_ms", "non-negative waits", waits, "uncapped WebRTC needs both endpoints")
        elif type(cap) is not int or cap != max_latency_ms or cap < 0:
            raise mismatch(f"{name}.max_latency_ms", max_latency_ms, cap, "max_latency_ms was not observed")
        bitrate = role.get("bitrate_bps")
        if type(bitrate) is not int or bitrate <= 0:
            raise mismatch(f"{name}.bitrate_bps", "> 0", bitrate, "runtime negotiated bitrate is required")
        if role.get("fallback", False) is not False or role.get("renegotiated", False) is not False:
            raise mismatch(f"{name}.fallback/renegotiated", (False, False), (role.get("fallback"), role.get("renegotiated")),
                           "Voice adapter fallback or renegotiation invalidates the run")
    encoded = data.get("encoded_bytes")
    if not isinstance(encoded, dict) or any(
            type(encoded.get(direction)) is not int or encoded[direction] < (0 if nonrecovery and direction == "down" else 1)
            for direction in ("up", "down")):
        raise mismatch("encoded_bytes", "positive up and down", encoded, "runtime encoded byte counters are required")
    if expected.transport == "webrtc-udp":
        for name, role in endpoints:
            sdp = role.get("sdp_features")
            if not isinstance(sdp, dict) or any(type(sdp.get(key)) is not bool for key in ("red", "inband_fec", "dred", "audio_nack")):
                raise mismatch(f"{name}.sdp_features", "feature flags", sdp, "runtime WebRTC SDP features are required")
            if sdp != data["sdp_features"]:
                raise mismatch(f"{name}.sdp_features", data["sdp_features"], sdp, "endpoint disagreement")
            if expected.name == "webrtc-chrome-tuned":
                if not sdp["red"] or not sdp["inband_fec"]:
                    raise mismatch(f"{name}.sdp_features", "RED and in-band FEC", sdp, "missing tuned Chrome features")
                _red_media(name, role.get("red_media"))
    if expected.transport == "webtransport":
        withdrawn = data.get("playout", {}).get("speaker_withdrawn_ms")
        if type(withdrawn) not in (int, float) or not 0 <= withdrawn < math.inf:
            raise mismatch("speaker_withdrawn_ms", 0, withdrawn, "a browser player must report its speaker clock")
        # Chromium played silence for what its late audio thread rendered, which the capture holds as speech.
        if withdrawn:
            raise mismatch("speaker_withdrawn_ms", 0, withdrawn, f"the caller's audio thread fell {withdrawn:.0f} ms behind its speaker")
    if "aec_mode" not in data or not isinstance(data["aec_mode"], str) or not data["aec_mode"]:
        raise mismatch("aec_mode", "observed mode", data.get("aec_mode"), "runtime AEC mode is required")
    # Epoch 4's browser AEC rows must carry the complete getSettings object that produced the
    # reported mode. Keep the Epoch 3 browser-baseline contract readable for old bundles.
    if epoch >= 4 and expected.presentation == "browser" and scenario_kind == "aec":
        settings = data.get("capture_settings")
        if not isinstance(settings, dict) or not settings:
            raise mismatch("capture_settings", "non-empty MediaStreamTrack.getSettings() object", settings,
                           "browser AEC mode has no live capture settings")
        setting_types = {
            "echoCancellation": bool,
            "noiseSuppression": bool,
            "autoGainControl": bool,
            "voiceIsolation": bool,
            "sampleRate": int,
            "channelCount": int,
        }
        for key, expected_type in setting_types.items():
            value = settings.get(key)
            if type(value) is not expected_type or (expected_type is int and value <= 0):
                shown = "positive integer" if expected_type is int else "boolean"
                raise mismatch(f"capture_settings.{key}", shown, value,
                               "complete live MediaStreamTrack.getSettings() is required")
        if expected.name.startswith("moq-js"):
            if data["aec_mode"] != "off":
                raise mismatch("aec_mode", "off", data["aec_mode"], "MoQ JS Epoch 4 AEC must use the uncancelled room track")
            for key in ("echoCancellation", "noiseSuppression", "autoGainControl"):
                if settings.get(key) is not False:
                    raise mismatch(f"capture_settings.{key}", False, settings.get(key),
                                   "MoQ JS Epoch 4 AEC must disable browser processing")
        else:
            if settings["echoCancellation"] is not True or data["aec_mode"] in ("off", "none"):
                raise mismatch("capture_settings.echoCancellation", True, settings["echoCancellation"],
                               "Epoch 4 browser AEC rows must retain a live browser canceller")
    versions = data.get("versions")
    expected_moq = _expected_moq_revision(diagnostic)
    pins = {f"caller.{key}" for key in expected.caller_components} | {f"agent.{key}" for key in expected.agent_components}
    if not isinstance(versions, dict) or versions.keys() != pins:
        raise mismatch("versions", sorted(pins), versions, "wrong set of runtime component pins")
    for name, pin in versions.items():
        component = name.rsplit(".", 1)[-1]
        valid_pin = isinstance(pin, str) and (
            PIN.fullmatch(pin)
            or (diagnostic and pin == "unpinned" and component in ("moq", "moq-relay"))
        )
        if not valid_pin:
            raise mismatch(f"versions.{name}", "pinned version or commit", pin, "invalid runtime component pin")
        if component in ("moq", "moq-relay") and pin != expected_moq:
            raise mismatch(f"versions.{name}", expected_moq, pin, f"wrong {component} revision")
    hop = data.get("hop", data.get("ice_pair"))
    if not isinstance(hop, dict) or _endpoint(hop.get("remote")) is None:
        raise mismatch("hop", "address pair", hop, "missing runtime media hop")
    if expected_remote is not None and hop["remote"] != expected_remote:
        raise mismatch("hop.remote", expected_remote, hop["remote"], "wrong impairment endpoint")
    local = _endpoint(hop.get("local"))
    peers = data["agent"].get("peer_history")
    first = peers[0] if isinstance(peers, list) and peers else None
    if not _endpoint(first, field="agent.peer_history[0]").startswith(f"{IMPAIRED_IP}:"):
        raise mismatch("agent.peer_history", f"{IMPAIRED_IP}:port", peers, "missing impaired caller peer")
    if not (require_rebind and local.startswith(f"{REBOUND_IP}:")) and first != local:
        raise mismatch("agent.peer_history[0]", local, first, "peer disagrees with caller hop")
    if expected.transport == "webrtc-udp":
        if require_rebind and (type(rebind_at_ms) not in (int, float) or not 0 <= rebind_at_ms < math.inf):
            raise mismatch("phase_evidence.rebound_ms", "finite non-negative timestamp", rebind_at_ms, "invalid rebind time")
        _signaling(data, hop["remote"], expected.topology == "p2p",
                   rebind_at_ms if require_rebind and not nonrecovery else None)
    interface = data.get("media_interface")
    if not isinstance(interface, str) or not interface.startswith("veth-"):
        raise mismatch("media_interface", "veth-*", interface, "Voice media must bind the dedicated veth interface")
    if expected_interface is not None and interface != expected_interface:
        raise mismatch("media_interface", expected_interface, interface, "wrong dedicated media leg")
    return VoiceManifest(expected.name, mode, expected.transport, expected.codec, rate, 1,
                         data["min_latency_ms"], data["max_latency_ms"], {k: int(v) for k, v in encoded.items()}, versions, hop, data)


def verify_uplink_log(row: VoiceRow, log: dict) -> None:
    """Require the agent's clocks for the caller's speech to be the ones that its kind of stack can observe."""
    # A browser hands speech over only as it plays. Every other agent says when it got it, and could use it then.
    if row.browser_agent == ("received" in log):
        raise ValueError(f"timestamps.json must {'not ' if row.browser_agent else ''}log when this agent received speech")
    # From Epoch 4 the harness plays that speech to the agent, the same way for every row.
    if VOICE_EPOCH >= 4 and row.browser_agent != ("audio" in log):
        raise ValueError(f"timestamps.json must {'' if row.browser_agent else 'not '}log when this agent played speech")


# The synthesizer hands speech over in the 20 ms frames every row sends.
TTS_CHUNK_MS = 20
# The grader allows the same runtimes this much to keep the locked AEC lead. A wrong speed
# drifts past it, while a busy host's stall that the synthesizer catches up on does not.
TTS_TOLERANCE_MS = 100
# No chunk may stall for as long as the shortest downlink blackout.
TTS_STALL_MS = 500


def verify_synthesis(work: Path, *, transport: str, reply_ms: float, speed: float) -> None:
    """Require the agent's observed chunk hand-offs to follow the shared synthesis schedule."""
    handoffs = read_json(work / "agent.json", "agent manifest").get("tts_handoff_ms")
    verify_handoffs(handoffs, transport=transport, reply_ms=reply_ms, speed=speed)
    events = [json.loads(line) for line in read_file(work / "agent.events.jsonl", "agent events").splitlines()]
    first = [event["monotonic_ms"] for event in events if event.get("event") == "first_audio"]
    if len(first) != 1 or type(first[0]) not in (int, float) or not abs(first[0] - handoffs[0]) <= 1:
        raise mismatch("first_audio", handoffs[0], first, "first_audio is not the first synthesized chunk's hand-off")


def verify_handoffs(handoffs, *, transport: str, reply_ms: float, speed: float, window=None) -> None:
    """Check the chunk clock carried in adapter.json, including on hosts without the agent event log."""
    if not isinstance(handoffs, list) or any(type(at) not in (int, float) or not 0 <= at < math.inf for at in handoffs):
        raise mismatch("tts_handoff_ms", "finite timestamps", handoffs, "agent did not observe its synthesis hand-offs")
    if not handoffs or len(handoffs) != math.ceil(reply_ms / TTS_CHUNK_MS):
        raise mismatch("tts_handoff_ms.length", math.ceil(reply_ms / TTS_CHUNK_MS), len(handoffs),
                       "agent did not synthesize the whole reply")
    if any(a > b for a, b in zip(handoffs, handoffs[1:])):
        raise ValueError("tts_handoff_ms timestamps went backwards")
    if window is not None and not window[0] <= handoffs[0] <= handoffs[-1] <= window[1]:
        raise ValueError("tts_handoff_ms outside the capture window")
    # A WebRTC track takes audio only as it plays, so its chunks may wait for real time.
    slowest = 1 if transport == "webrtc-udp" else speed
    elapsed = [at - handoffs[0] for at in handoffs]
    # Differences of large monotonic floats round.
    for index, at in enumerate(elapsed):
        due = index * TTS_CHUNK_MS / speed
        if at < due - 0.001:
            raise mismatch(f"tts_handoff_ms[{index}]", due, at, "synthesis outran the shared schedule")
    late = [at - index * TTS_CHUNK_MS / slowest for index, at in enumerate(elapsed)]
    median, worst = statistics.median(late), max(late)
    if median > TTS_TOLERANCE_MS or worst > TTS_STALL_MS:
        raise mismatch("tts_late_ms.median/worst", (TTS_TOLERANCE_MS, TTS_STALL_MS), (median, worst),
                       "synthesis fell behind the shared schedule")


def verify_silence(work: Path) -> None:
    """Require a call without a reply to show none: no announced speech, and an empty capture."""
    log = work / "agent/agent.events.jsonl"
    # An agent that never spoke may have had nothing to log.
    lines = read_file(log, "agent events").splitlines() if log.is_symlink() or log.exists() else []
    events = [json.loads(line) for line in lines]
    if any(event.get("event") == "first_audio" for event in events):
        raise mismatch("first_audio", "absent", "present", "the agent announced a reply that it never synthesized")
    reply = work / "caller/downlink.wav"
    if reply.is_symlink() or not reply.is_file():
        raise ValueError("missing or symlinked downlink.wav")
    if len(read_wav(reply)):
        raise mismatch("downlink.wav", "empty", "samples", "the caller captured a reply that the agent never sent")


def verify_detection(backend: dict, adapter: dict) -> None:
    """Require the published detection to be the caller's own observation on the utterance's clock."""
    if not graded_outages(backend.get("profile")):
        return
    if "rebind_detected_monotonic_ms" not in adapter:
        raise mismatch("rebind_detected_monotonic_ms", "time or null", "missing", "the caller did not say what it noticed")
    at, detected = adapter["rebind_detected_monotonic_ms"], backend.get("rebind_detected_ms")
    if (at is None) != (detected is None) or at is not None and (
            type(at) not in (int, float) or not math.isfinite(at) or at < backend["anchor_ms"]
            or at - backend["anchor_ms"] != detected):
        raise mismatch("rebind_detected_ms", at, detected, "rebind_detected_ms does not match the caller's observation")


def merge_roles(work: Path, backend: dict, *, nonrecovery: bool = False) -> dict:
    """Combine observations at the senders, rejecting conflicting session data."""
    caller = read_json(work / "caller/caller.json", "caller manifest")
    agent = read_json(work / "agent/agent.json", "agent manifest")
    if caller.get("mode") != "sender" or agent.get("mode") not in ("agent", "receiver"):
        raise mismatch("mode", "sender and agent/receiver", (caller.get("mode"), agent.get("mode")), "invalid roles")
    shared = ("adapter", "transport", "topology", "codec", "negotiated_codec", "sample_rate_hz", "channels", "max_latency_ms")
    encoded = {}
    for role, data, direction in (("caller", caller, "up"), ("agent", agent, "down")):
        if "synthetic" in data:
            raise mismatch(f"{role}.synthetic", "absent", data["synthetic"], "synthetic live observation")
        for key in shared:
            if key not in data:
                raise mismatch(f"{role}.{key}", "present", "missing", "missing endpoint observation")
            if data[key] != caller[key]:
                raise mismatch(f"{role}.{key}", caller[key], data[key], "endpoint disagreement")
        counters = data.get("encoded_bytes")
        count = counters.get(direction) if isinstance(counters, dict) else None
        if type(count) is not int or count < (0 if nonrecovery and direction == "down" else 1):
            raise mismatch(f"{role}.encoded_bytes.{direction}", "> 0", count, "missing encoded byte count")
        encoded[direction] = count
        if data.get("fallback", False) is not False or data.get("renegotiated", False) is not False:
            raise mismatch(f"{role}.fallback/renegotiated", (False, False),
                           (data.get("fallback"), data.get("renegotiated")), "fallback or renegotiation invalidates the run")
        if type(data.get("bitrate_bps")) is not int or data["bitrate_bps"] <= 0:
            raise mismatch(f"{role}.bitrate_bps", "> 0", data.get("bitrate_bps"), "runtime negotiated bitrate is required")
        _verify_backends(role, data, nonrecovery)
    caller_versions = caller.get("versions")
    agent_versions = agent.get("versions")
    if not all(isinstance(pins, dict) and pins for pins in (caller_versions, agent_versions)):
        raise mismatch("versions", "component pins", (caller_versions, agent_versions), "missing endpoint component pins")
    for name in caller_versions.keys() & agent_versions.keys():
        if caller_versions[name] != agent_versions[name]:
            raise mismatch(f"versions.{name}", caller_versions[name], agent_versions[name], "endpoint disagreement")
    target = backend["target"]
    if agent.get("local") != target:
        raise mismatch("agent.local", target, agent.get("local", "missing"), "agent did not use the negotiated socket")
    if caller["transport"] == "webtransport":
        paths = media_paths(backend, VOICE_ROWS[caller["adapter"]], scenario_policy(backend["profile"]))
        pair = flows.flow_pair(paths[0])
        flows.check_pair(caller.get("hop"), pair)
        caller.update(hop=pair, media_interface=paths[0]["interface"],
                      hop_history=[dict(flows.flow_pair(path), interface=path["interface"]) for path in paths])
        agent["peer_history"] = [path["local"] for path in paths]
    caller["encoded_bytes"] = encoded
    caller["versions"] = {f"{role}.{name}": pin for role, data in (("caller", caller), ("agent", agent))
                          for name, pin in data["versions"].items()}
    caller["agent"] = agent
    (work / "adapter.json").write_text(json.dumps(caller))
    metadata = {}
    owned = {"scenario", "scenario_kind", "rebind_ms", "ip_rebind_ms", "rebind_window_ms",
             "uplink_asset_id", "downlink_asset_id", "echo_gain", *AEC_KEYS}
    for role in ("caller", "agent"):
        path = work / role / f"{role}.metadata.json"
        values = read_json(path, f"{role} metadata")
        if not isinstance(values, dict):
            raise ValueError(f"{role} metadata must be an object")
        forbidden = owned & values.keys()
        if forbidden:
            raise mismatch(f"{role}.metadata", "runtime-only keys", sorted(forbidden),
                           "adapter attempted to overwrite runner metadata")
        for key, value in values.items():
            if key in metadata and metadata[key] != value:
                raise mismatch(key, metadata[key], value, "conflicting endpoint metadata")
            metadata[key] = value
    return metadata
