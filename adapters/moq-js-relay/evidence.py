"""Turn what each role observed into the runner's evidence."""

import math
import re


def h264(codec):
    """Whether a WebCodecs codec string names H.264."""
    return codec.startswith(("avc1.", "avc3."))


def downstream(metrics):
    """Read only the isolated relay's subscriber payload, excluding wire overhead."""
    count, = re.findall(r'^moq_relay_bytes_total\{[^}]*role="subscriber"[^}]*\} (\d+)$', metrics, re.M)
    if not int(count):
        raise ValueError("no relay egress")
    return int(count)


def upstream(layers, audio):
    """Count output from all on-demand encoders, including switches between rungs."""
    for layer in (*layers, audio):
        if type(layer.get("bytes")) is not int or layer["bytes"] < 0:
            raise ValueError("missing layer bytes")
    if not all(h264(layer["catalog"]["codec"]) for layer in layers) or audio["catalog"]["codec"] != "opus":
        raise ValueError("unexpected codec")
    video = sum(layer["bytes"] for layer in layers)
    if not video or not audio["bytes"]:
        raise ValueError("missing H.264 or Opus")
    return video + audio["bytes"]


def active(layers):
    """List the rungs whose encoder produced output for the relay."""
    return [{"name": layer["name"], "frames_sent": layer["frames"], "bytes_sent": layer["bytes"]}
            for layer in layers if layer["frames"]]


def offered(renditions):
    """Order the catalog the subscriber received from the lowest rung up."""
    return sorted(renditions, key=lambda rendition: rendition["width"] * rendition["height"])


def trim(marks, samples, origin, rate):
    """Drop what the tap recorded before the source began.

    Returns how many samples to skip and the timestamps of the rest.
    """
    for index, mark in enumerate(marks):
        end = marks[index + 1]["sample"] if index + 1 < len(marks) else samples
        early = max(0, math.ceil((origin - mark["capture_ms"]) * rate / 1000))
        first = mark["sample"] + early
        if first < end:
            kept = [{"sample": first, "capture_ms": mark["capture_ms"] + early * 1000 / rate}, *marks[index + 1:]]
            return first, [{"sample": entry["sample"] - first, "capture_ms": entry["capture_ms"]} for entry in kept]
    raise ValueError("no audio was recorded after the origin")
