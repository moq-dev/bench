"""Turn what each role observed into the runner's evidence."""

import re


def egress(metrics):
    """Read the media payload the relay sent its subscribers, which excludes wire overhead."""
    count, = re.findall(r'^moq_relay_bytes_total\{[^}]*role="publisher"[^}]*\} (\d+)$', metrics, re.M)
    if not int(count):
        raise ValueError("no relay egress")
    return int(count)


def video(renditions):
    """Keep the video renditions of a report or catalog."""
    return {name: entry for name, entry in renditions.items() if name.startswith("video/")}


def encoded(final):
    """Count output from all on-demand encoders, including switches between rungs."""
    renditions = final["renditions"]
    if not renditions["audio"]["bytes"] or not any(entry["bytes"] for entry in video(renditions).values()):
        raise ValueError("missing H.264 or Opus")
    return sum(entry["bytes"] for entry in renditions.values())


def active(final):
    """List the rungs whose encoder produced output for the relay."""
    return [{"name": name, "frames_sent": entry["frames"], "bytes_sent": entry["bytes"]}
            for name, entry in video(final["renditions"]).items() if entry["frames"]]


def estimates(reports):
    """List Chromium's send estimates. Without any, MoQ never adapts, which no shipping browser does."""
    rates = [report["transport"]["rate"] for report in reports if report["transport"].get("rate")]
    if not rates:
        raise ValueError("WebTransport.getStats() reported no estimatedSendRate")
    return rates


def offered(renditions):
    """Order the catalog the subscriber received from the lowest rung up."""
    return sorted(renditions, key=lambda rendition: rendition["width"] * rendition["height"])
