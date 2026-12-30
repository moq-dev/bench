"""Voice report and timeline validation."""

import json

from .. import perceptual
from . import registry
from .normalize import SUPPORTED_TEXT_NORMALIZER_VERSIONS

EPOCH, SCHEMA_VERSION = registry.SELECTED.number, registry.SELECTED.schema_version
SUPPORTED_SCHEMA_VERSIONS = tuple(range(1, max(epoch.schema_version for epoch in registry.EPOCHS.values()) + 1))
TURN_LOSS_MS = 200.0
SUITE = "voice"
# Every file a graded cell holds.
EVIDENCE = ("report.json", "transcript.json", "voice-timeline.jsonl", "conversation.wav", "reply-timeline.jsonl", "reply.wav")


def validate(report):
    """Reject reports that expose conditional scores without interruption data."""
    version, epoch = report.get("schema_version"), registry.EPOCHS.get(report.get("epoch"))
    if version not in SUPPORTED_SCHEMA_VERSIONS or report.get("suite") != SUITE or epoch is None or version < epoch.first_schema:
        raise ValueError("unsupported voice report schema")
    sections = [value for value in (report.get("uplink"), report.get("downlink")) if isinstance(value, dict)]
    if version >= 19 and len(sections) != 2:
        raise ValueError("voice report requires both uplink and downlink")
    if not sections:
        raise ValueError("voice report has no media section")
    aec = report.get("aec")
    if aec is not None and not isinstance(aec, dict):
        raise ValueError("invalid AEC report")
    registry.validate(report, version)
    if version >= 15 and any(len({section[key] is None for key in perceptual.DNSMOS}) != 1 for section in sections):
        raise ValueError("incomplete DNSMOS triple")
    if version >= 16 and isinstance(report.get("uplink"), dict):
        _validate_turn(report["uplink"], version)
    down = report.get("downlink")
    if version >= 21 and isinstance(down, dict) and report.get("scenario") != "aec" and "ttfa_ms" in down:
        # Both come from the same received speech.
        if (down["added_delay_ms"] is None) != (down["ttfa_ms"] is None):
            raise ValueError("added_delay_ms does not match ttfa_ms")
    if version >= 4:
        normalizer_version = report.get("text_normalizer_version")
        expected_normalizer = 2 if epoch.number >= 4 else 1
        if type(normalizer_version) is not int or normalizer_version not in SUPPORTED_TEXT_NORMALIZER_VERSIONS or normalizer_version != expected_normalizer:
            raise ValueError("missing or invalid voice provenance text_normalizer_version")
        for key in ("asr_model_sha256", *(("corpus_manifest_sha256",) if version >= 7 else ())):
            digest = report.get(key)
            if not isinstance(digest, str) or len(digest) != 64 or any(char not in "0123456789abcdef" for char in digest):
                raise ValueError(f"missing or invalid voice provenance {key}")
    if version >= 15:
        if report.get("dnsmos_model_sha256") != perceptual.DNSMOS_MODEL[1]:
            raise ValueError("missing or invalid dnsmos_model_sha256")
        if (report.get("scenario") == "aec") != (aec is not None):
            raise ValueError("AEC report does not match scenario")
        if aec is not None and report.get("aecmos_model_sha256") != perceptual.AECMOS_MODEL[1]:
            raise ValueError("missing or invalid aecmos_model_sha256")
    return report


def _validate_turn(up, version):
    """Require the end of the turn, what was lost there and when it arrived to tell one story."""
    lost, late, heard = up["trailing_lost_ms"], up["end_of_turn_ms"], up["speech_coverage_pct"] > 0
    if late is not None and lost >= TURN_LOSS_MS:
        raise ValueError("end_of_turn_ms requires the turn's ending")
    if late is not None and not heard:
        raise ValueError("end_of_turn_ms requires received speech")
    if late is None and lost < TURN_LOSS_MS and heard:
        raise ValueError("end_of_turn_ms may be null only for lost or unmatched speech")
    if version >= 20:
        arrived = up["speech_arrived_ms"]
        if (arrived is None) != (late is None) or arrived is not None and arrived > late:
            raise ValueError("speech_arrived_ms does not match end_of_turn_ms")


def serialize(report):
    """Validate and serialize one complete voice report."""
    validate(report)
    return json.dumps(report, indent=2, allow_nan=False) + "\n"
