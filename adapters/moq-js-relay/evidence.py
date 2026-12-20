"""Encoded media offered to each link before shaper loss."""

import re


def downstream(metrics):
    """Read only the isolated relay's subscriber payload, excluding wire overhead."""
    count, = re.findall(r'^moq_relay_bytes_total\{[^}]*role="subscriber"[^}]*\} (\d+)$', metrics, re.M)
    if not int(count):
        raise ValueError("no relay egress")
    return int(count)


def upstream(layers):
    """Count output from all on-demand encoders, including switches between rungs."""
    video, sound = [], []
    for layer in layers:
        codec = (layer.get("catalog") or {}).get("codec", "")
        count = layer.get("bytes")
        if type(count) is not int or count < 0:
            raise ValueError("missing layer bytes")
        if codec.startswith(("avc1.", "avc3.")):
            video.append(count)
        elif codec == "opus":
            sound.append(count)
        else:
            raise ValueError(f"unexpected codec {codec}")
    if len(video) < 2 or not sum(video) or len(sound) != 1 or not sound[0]:
        raise ValueError("missing H.264 ladder or Opus")
    return sum(video) + sound[0]
