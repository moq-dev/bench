"""Put every row's media on one plane: when it reaches the user's screen and speaker."""

import json
import math
from pathlib import Path

from grader.audio import read_wav
from grader.grade import clocks
from grader.y4m import Video
from .matrix import POLICY, ROWS, SEEDS, Cell

DEVICE = POLICY["presentation"]
REFRESH_MS = 1000 / DEVICE["refresh_hz"]


def near(value, expected, tolerance):
    """Compare an observed delay with the reference device."""
    return type(value) in (int, float) and abs(value - expected) <= tolerance


def check_speaker(observed):
    """Require a browser to have heard its audio on the reference speaker."""
    if not isinstance(observed, dict):
        raise ValueError("missing the browser's presentation delays")
    if not near(observed.get("audio_output_ms"), DEVICE["audio_output_ms"], DEVICE["audio_tolerance_ms"]):
        raise ValueError(f"expected {DEVICE['audio_output_ms']} ms of audio output, got {observed.get('audio_output_ms')}")


def speaker(blocks):
    """Play handed-off audio on the reference speaker."""
    return [{**block, "capture_ms": block["capture_ms"] + DEVICE["audio_output_ms"]} for block in blocks]


def check(observed, frames, *, canvas):
    """Require a browser to have played on the reference device."""
    check_speaker(observed)
    refresh, playing, scanout, feedback = (
        observed.get(key) for key in ("refresh_ms", "playing_refresh_ms", "scanout_ms", "display_feedback_ms"))
    # Chromium can slow the display once video plays, so the refresh before it proves nothing.
    for value in (refresh, playing) if frames else (refresh,):
        if not near(value, REFRESH_MS, DEVICE["refresh_tolerance_ms"]):
            raise ValueError(f"expected a {REFRESH_MS:.2f} ms refresh, got {value}")
    if observed.get("decoded_frames") != frames:
        raise ValueError("receiver.presentation does not cover every frame in timestamps.json")
    if canvas:
        withdrawn = observed.get("speaker_withdrawn_ms")
        if type(withdrawn) not in (int, float) or withdrawn != 0:
            raise ValueError(f"expected zero speaker clock withdrawals, got {withdrawn}")
        # A canvas has no video compositor timestamp. Its next rAF still needs a full scanout.
        if feedback is not None or scanout != (refresh if frames else 0):
            raise ValueError("expected one refresh of canvas scanout without display feedback")
    elif feedback is None:
        # Without any video there is no display feedback to complete.
        if frames or scanout != 0:
            raise ValueError("missing display feedback")
    elif scanout not in (0, refresh) or not near(feedback, refresh - scanout, refresh / 2):
        # A real display reports the scanout itself. Headless output has it added. Feedback is
        # noisy and moves no timestamp, so it only has to name the right refresh.
        raise ValueError(f"expected one refresh of scanout, got {feedback} ms reported plus {scanout} ms added")


def project(log, seed):
    """Play hand-off times on the reference device."""
    # 30 fps lands on the same part of every other refresh for a whole run. Spread
    # that part over the seeds, so no row's median depends on where it happens to fall.
    phase = SEEDS.index(seed) * REFRESH_MS / len(SEEDS)
    first = log["origin_ms"] + phase
    video, previous = [], -math.inf
    for frame in log["video"]:
        # Wait for the next refresh, ignoring float error on an exact one, then scan out.
        refresh = math.ceil((frame["capture_ms"] - first) / REFRESH_MS - 1e-6) + 1
        # Order frames replaced within one refresh a microsecond apart, as chromium/media.mjs does.
        previous = max(first + refresh * REFRESH_MS, previous + 0.001)
        video.append({**frame, "capture_ms": previous})
    applied = dict(refresh_ms=REFRESH_MS, phase_ms=phase, scanout_ms=REFRESH_MS, audio_output_ms=DEVICE["audio_output_ms"])
    return {**log, "video": video, "audio": speaker(log["audio"])}, applied


def present(cell: Cell, seed: int, manifest: dict, work: Path):
    """Leave timestamps.json on the user's plane and return the evidence for how it got there."""
    path = work / "timestamps.json"
    # Reject a bad capture first, since a delay could hide it.
    clocks(path, len(Video(work / "video.y4m")), len(read_wav(work / "audio.wav")))
    log = json.loads(path.read_text())
    receiver = manifest.get("receiver")
    observed = receiver.get("presentation") if isinstance(receiver, dict) else None
    evidence = dict(plane="user", source=cell.presentation, device=DEVICE)
    if cell.presentation == "browser":
        check(observed, len(log["video"]), canvas=ROWS[cell.adapter].transport == "webtransport")
        return {**evidence, "observed": observed}
    if observed is not None:
        raise ValueError("a native row must log hand-off times and leave output delay to the runner")
    shown, applied = project(log, seed)
    path.write_text(json.dumps(shown))
    return {**evidence, "applied": applied, "raw_timestamps": log}
