"""Time every reply at the user's speaker, and every turn where the agent takes the audio."""

import json
from pathlib import Path

from grader.audio import read_wav
from grader.voice.score import _clock
from ..presentation import DEVICE, check_speaker, speaker
from .matrix import VoiceRow

SPEAKER = {key: DEVICE[key] for key in ("audio_output_ms", "audio_tolerance_ms")}


def _log(work: Path, role: str, capture: str, stamps: str, window: tuple[float, float], *,
         allow_empty: bool = False, min_latency_ms: int = 0) -> tuple[dict, float]:
    """Read one endpoint's own capture times, rejecting a bad clock before a delay could hide it."""
    for name in (capture, stamps):
        path = work / role / name
        if path.is_symlink() or not path.is_file():
            raise ValueError(f"missing Voice capture {name}")
        # Only the receiving role can supply this direction to the grader.
        path.rename(work / name)
    samples = len(read_wav(work / capture))
    if not samples and not allow_empty:
        raise ValueError(f"{capture} is empty")
    clock, origin = _clock(work / stamps, samples, min_latency_ms)
    log = json.loads((work / stamps).read_text())
    times = ([] if not samples and allow_empty else [origin])
    times += [*(block["capture_ms"] for block in log.get("audio", ())), *(chunk["received_ms"] for chunk in log.get("received", ()))]
    if any(not window[0] <= time <= window[1] for time in times):
        raise ValueError(f"{stamps} is not on the capture's monotonic clock")
    return log, origin + clock[-1] if len(clock) else origin


def present(row: VoiceRow, kind: str, manifest: dict, work: Path, *, allow_empty_downlink: bool = False) -> None:
    """Leave the reply on the user's plane and write presentation.json, the evidence for how it got there."""
    if (work / "presentation.json").exists():
        raise FileExistsError(work / "presentation.json")
    first, *_, last = (work / "wire_bytes_series.jsonl").read_text().splitlines()
    window = json.loads(first)["timestamp_ms"], json.loads(last)["timestamp_ms"]
    agent_floor = manifest["agent"].get("min_latency_ms") or 0
    caller, heard = _log(work, "agent", "audio.wav", "timestamps.json", window,
                         min_latency_ms=agent_floor)
    reply, played = _log(work, "caller", "downlink.wav", "downlink_timestamps.json", window,
                         allow_empty=allow_empty_downlink)
    metadata = json.loads((work / "metadata.json").read_text())
    handoffs = manifest["agent"].get("tts_handoff_ms", [])
    if not handoffs and not allow_empty_downlink:
        raise ValueError("the agent must report its first synthesized chunk")
    handoff = handoffs[0] if handoffs else reply["origin_ms"]
    if not allow_empty_downlink and any(abs(origin - handoff) > 1 for origin in (reply["origin_ms"], metadata.get("burst_origin_ms", handoff))):
        raise ValueError("the reply must be timed from the agent's first hand-off")
    # The agent feeds a recognizer. It has no speaker to wait for.
    if manifest["agent"].get("presentation") is not None:
        raise ValueError("an agent must log hand-off times, because it has no output device")
    # Every other agent queues speech behind what it is still playing, and has to say when it got it.
    if row.browser_agent == ("received" in caller):
        raise ValueError(f"timestamps.json must {'not ' if row.browser_agent else ''}log when this agent received speech")
    downlink = _downlink(row, kind, manifest)
    if "applied" in downlink:
        downlink["raw_timestamps"] = reply
        if reply["audio"]:
            played += DEVICE["audio_output_ms"]
    # The reply can start first in echo tests. Exclude browser launch and shutdown at both ends.
    starts = [caller["origin_ms"]]
    if reply["audio"] or not allow_empty_downlink:
        starts.append(reply["origin_ms"])
    active_ms = [min(starts), max(heard, played)]
    # Presenting twice would delay the reply twice, so the evidence can only be written once.
    with (work / "presentation.json").open("x") as evidence:
        json.dump(dict(uplink=dict(plane="agent", source="hand-off"), downlink=downlink, active_ms=active_ms), evidence)
    if "applied" in downlink:
        (work / "downlink_timestamps.json").write_text(json.dumps({**reply, "audio": speaker(reply["audio"])}))


def _downlink(row, kind, manifest):
    """Derive the device and delay from the caller's runtime observations."""
    if manifest["agent"].get("presentation") is not None:
        raise ValueError("an agent must log hand-off times, because it has no output device")
    observed = manifest.get("presentation")
    downlink = dict(plane="user", source=row.presentation, device=SPEAKER)
    if row.presentation == "browser":
        if kind == "aec" and observed == {"device": "room"}:
            downlink = dict(plane="room", source="room")
        else:
            check_speaker(observed)
        downlink["observed"] = observed
    elif observed is not None:
        raise ValueError("a native row must log hand-off times and leave output delay to the runner")
    else:
        downlink.update(applied=dict(audio_output_ms=DEVICE["audio_output_ms"]))
    return downlink


def verify_presentation(row, kind, manifest, presentation, window):
    """Recheck both playback planes and the resource measurement interval."""
    expected = _downlink(row, kind, manifest)
    downlink = presentation.get("downlink")
    if (presentation.get("uplink") != dict(plane="agent", source="hand-off") or not isinstance(downlink, dict)
            or any(downlink.get(key) != expected[key] for key in ("plane", "source"))):
        raise ValueError("presentation.json names the wrong plane or source")
    if "applied" in expected:
        raw = downlink.get("raw_timestamps")
        origin = raw.get("origin_ms") if isinstance(raw, dict) else None
        handoffs = manifest["agent"].get("tts_handoff_ms")
        if (type(origin) not in (int, float)
                or (handoffs and (not window[0] <= origin <= window[1] or abs(origin - handoffs[0]) > 1))
                or (not handoffs and (manifest["encoded_bytes"]["down"] or raw.get("audio") != []))):
            raise ValueError("presentation.json reply origin disagrees with the first hand-off")
        expected["raw_timestamps"] = raw
    if downlink != expected:
        raise ValueError("presentation.json disagrees with the caller's device or delays")
    active = presentation.get("active_ms")
    if (not isinstance(active, list) or len(active) != 2 or any(type(at) not in (int, float) for at in active)
            or not window[0] <= active[0] < active[1] <= window[1]):
        raise ValueError("presentation.json active_ms outside the capture window")
