"""Voice report and timeline validation."""

import json
import math

from .. import perceptual
from .normalize import SUPPORTED_TEXT_NORMALIZER_VERSIONS

SCHEMA_VERSION = 20
TURN_LOSS_MS = 200.0
SUPPORTED_SCHEMA_VERSIONS = tuple(range(1, SCHEMA_VERSION + 1))
EPOCH = 3
# The first schema of each epoch.
EPOCHS = {1: 1, 2: 19, 3: 20}
SUITE = "voice"
# Every file a graded cell holds.
EVIDENCE = ("report.json", "transcript.json", "voice-timeline.jsonl", "conversation.wav", "reply-timeline.jsonl", "reply.wav")
PAIRED = ("speech_coverage_pct", "audio_coverage_pct", "silence_pct", "underruns")


def validate(report):
    """Reject reports that expose conditional scores without interruption data."""
    version = report.get("schema_version")
    if version not in SUPPORTED_SCHEMA_VERSIONS or report.get("suite") != SUITE or version < EPOCHS.get(report.get("epoch"), math.inf):
        raise ValueError("unsupported voice report schema")
    sections = [value for value in (report.get("uplink"), report.get("downlink")) if isinstance(value, dict)]
    if not sections:
        raise ValueError("voice report has no media section")
    for section in sections:
        for key in PAIRED:
            if key not in section or type(section[key]) not in (int, float) or not math.isfinite(section[key]):
                raise ValueError(f"missing paired voice metric {key}")
        for key in ("speech_coverage_pct", "audio_coverage_pct", "silence_pct"):
            if not 0 <= section[key] <= 100:
                raise ValueError(f"invalid voice percentage {key}")
        if type(section["underruns"]) is not int or section["underruns"] < 0:
            raise ValueError("invalid voice underruns")
        if version >= 15:
            perceptual.validate(section)
        if version == 1:
            continue
        for key in ("barge_in_stop_ms", "barge_in_post_stop_leak_ms", "post_interrupt_wire_bytes", "post_interrupt_tail_wire_bytes"):
            if key in section and section[key] is not None:
                if type(section[key]) not in (int, float) or not math.isfinite(section[key]) or section[key] < 0:
                    raise ValueError(f"invalid barge-in metric {key}")
    if version >= 16 and isinstance(report.get("uplink"), dict):
        up = report["uplink"]
        lost = up.get("trailing_lost_ms")
        if type(lost) not in (int, float) or not math.isfinite(lost) or lost < 0:
            raise ValueError("missing or invalid trailing_lost_ms")
        late = up.get("end_of_turn_ms")
        if "end_of_turn_ms" not in up or (late is not None and (
                type(late) not in (int, float) or not math.isfinite(late) or lost >= TURN_LOSS_MS)):
            raise ValueError("missing or invalid end_of_turn_ms")
        if late is not None and up["speech_coverage_pct"] == 0:
            raise ValueError("end_of_turn_ms requires received speech")
        if late is None and lost < TURN_LOSS_MS and up["speech_coverage_pct"] > 0:
            raise ValueError("end_of_turn_ms may be null only for lost or unmatched speech")
        if version >= 20:
            arrived = up.get("speech_arrived_ms")
            if "speech_arrived_ms" not in up or (arrived is None) != (late is None) or (arrived is not None and (
                    type(arrived) not in (int, float) or not math.isfinite(arrived) or arrived > late)):
                raise ValueError("missing or invalid speech_arrived_ms")
    if version >= 4:
        normalizer_version = report.get("text_normalizer_version")
        if type(normalizer_version) is not int or normalizer_version not in SUPPORTED_TEXT_NORMALIZER_VERSIONS:
            raise ValueError("missing or invalid voice provenance text_normalizer_version")
        for key in ("asr_model_sha256", *(("corpus_manifest_sha256",) if version >= 7 else ())):
            digest = report.get(key)
            if not isinstance(digest, str) or len(digest) != 64 or any(char not in "0123456789abcdef" for char in digest):
                raise ValueError(f"missing or invalid voice provenance {key}")
    aec = report.get("aec")
    if version >= 15:
        if report.get("dnsmos_model_sha256") != perceptual.DNSMOS_MODEL[1]:
            raise ValueError("missing or invalid dnsmos_model_sha256")
        if (report.get("scenario") == "aec") != (aec is not None):
            raise ValueError("AEC report does not match scenario")
        if aec is not None and report.get("aecmos_model_sha256") != perceptual.AECMOS_MODEL[1]:
            raise ValueError("missing or invalid aecmos_model_sha256")
    if aec is not None:
        if not isinstance(aec, dict):
            raise ValueError("invalid AEC report")
        required = ("erle_db", "false_barge_in_rate_pct", "double_talk_wer", "entity_accuracy_pct", "speech_coverage_pct")
        if version >= 15:
            required += ("aecmos_echo", "aecmos_deg")
        for key in required:
            if key not in aec or aec[key] is None or type(aec[key]) not in (int, float) or not math.isfinite(aec[key]):
                raise ValueError(f"missing paired AEC metric {key}")
        if not 0 <= aec["false_barge_in_rate_pct"] <= 100 or not 0 <= aec["entity_accuracy_pct"] <= 100 or not 0 <= aec["speech_coverage_pct"] <= 100:
            raise ValueError("invalid AEC percentage")
    return report


def serialize(report):
    """Validate and serialize one complete voice report."""
    validate(report)
    return json.dumps(report, indent=2, allow_nan=False) + "\n"
