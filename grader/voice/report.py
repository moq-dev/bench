"""Voice epoch-1 report and timeline validation."""

import json
import math

SCHEMA_VERSION = 1
EPOCH = 1
SUITE = "voice"
PAIRED = ("speech_coverage_pct", "audio_coverage_pct", "silence_pct", "underruns")


def validate(report):
    """Reject reports that expose conditional scores without interruption data."""
    if report.get("schema_version") != SCHEMA_VERSION or report.get("suite") != SUITE or report.get("epoch") != EPOCH:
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
    return report


def serialize(report):
    """Validate and serialize one complete voice report."""
    validate(report)
    return json.dumps(report, indent=2, allow_nan=False) + "\n"
