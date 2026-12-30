"""Schema v14 summaries shared by the grader and timeline."""

import json
import math

import numpy as np

from . import perceptual
from .av import registry

EPOCH, SCHEMA_VERSION = registry.SELECTED.number, registry.SELECTED.schema_version
SUPPORTED_SCHEMA_VERSIONS = tuple(range(1, max(epoch.schema_version for epoch in registry.EPOCHS.values()) + 1))
STARTUP = ("time_to_first_frame_ms", "time_to_720p_ms", "time_to_first_audio_ms")


def percentiles(values):
    """Report unavailable measurements as null, including complete outages."""
    if not values:
        return None
    median, high, tail = np.percentile(values, [50, 95, 99])
    return {"p50": float(median), "p95": float(high), "p99": float(tail)}


def serialize(startup, video, audio, sync, *, dnsmos_model_sha256):
    """Require startup, paired coverage and interruption metrics at the output boundary."""
    if not isinstance(startup, dict) or startup.keys() != {"warmup_s", *STARTUP}:
        raise ValueError("missing or invalid startup")
    if type(startup["warmup_s"]) is not int or startup["warmup_s"] < 0:
        raise ValueError("invalid warmup_s")
    for key in STARTUP:
        value = startup[key]
        if value is not None and (type(value) not in (int, float) or not math.isfinite(value) or value < 0):
            raise ValueError(f"invalid {key}")
    if type(video.get("unreadable_frames")) is not int or video["unreadable_frames"] < 0:
        raise ValueError("missing or invalid unreadable_frames")
    jitter = video.get("cadence_jitter_ms")
    if "cadence_jitter_ms" not in video or jitter is not None and (
        type(jitter) not in (int, float) or not math.isfinite(jitter) or jitter < 0
    ):
        raise ValueError("missing or invalid cadence_jitter_ms")
    lip = sync.get("lip_sync_ms")
    if "lip_sync_ms" not in sync:
        raise ValueError("missing or invalid lip_sync_ms")
    if lip is not None:
        if not isinstance(lip, dict):
            raise ValueError("missing or invalid lip_sync_ms")
        for key in ("p05", "p50", "p95", "abs_p95", "p99"):
            value = lip.get(key)
            if type(value) not in (int, float) or not math.isfinite(value):
                raise ValueError("missing or invalid lip_sync_ms")
        if lip["abs_p95"] < 0:
            raise ValueError("missing or invalid lip_sync_ms")
    recovery = video.get("recovery")
    if recovery is not None:
        if not isinstance(recovery, dict) or recovery.keys() != {"time_to_720p_ms", "time_to_latency_ms"}:
            raise ValueError("missing or invalid recovery")
        for key, value in recovery.items():
            if value is not None and (type(value) not in (int, float) or not math.isfinite(value) or value < 0):
                raise ValueError(f"invalid recovery.{key}")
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
    perceptual.validate(audio)
    if dnsmos_model_sha256 != perceptual.DNSMOS_MODEL[1]:
        raise ValueError("missing or invalid dnsmos_model_sha256")
    return (
        json.dumps(
            {
                "schema_version": SCHEMA_VERSION,
                "epoch": EPOCH,
                "dnsmos_model_sha256": dnsmos_model_sha256,
                "startup": startup,
                "video": video,
                "audio": audio,
                "av_sync": sync,
            },
            indent=2,
            allow_nan=False,
        )
        + "\n"
    )
