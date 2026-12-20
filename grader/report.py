"""Schema v2 summaries shared by the grader and timeline."""

import json

import numpy as np

SCHEMA_VERSION = 2
EPOCH = 1
SUPPORTED_SCHEMA_VERSIONS = (1, SCHEMA_VERSION)


def percentiles(values):
    """Report unavailable measurements as null, including complete outages."""
    if not values:
        return None
    median, high = np.percentile(values, [50, 95])
    return {"p50": float(median), "p95": float(high)}


def serialize(video, audio, sync):
    """Require paired coverage and interruption metrics at the output boundary."""
    for section, required in (
        (video, {"vmaf", "frames_received_pct", "freeze_pct", "max_freeze_ms"}),
        (audio, {"visqol_mos", "audio_coverage_pct", "silence_pct", "underruns"}),
    ):
        for key in required:
            if key not in section or (
                key not in {"vmaf", "visqol_mos"} and type(section[key]) not in (int, float)
            ):
                raise ValueError(f"missing or invalid {key}")
            if key.endswith("_pct") and not 0 <= section[key] <= 100:
                raise ValueError(f"invalid percentage for {key}")
    return (
        json.dumps(
            {"schema_version": SCHEMA_VERSION, "epoch": EPOCH, "video": video, "audio": audio, "av_sync": sync},
            indent=2,
            allow_nan=False,
        )
        + "\n"
    )
