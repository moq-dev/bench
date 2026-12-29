"""Runtime evidence for sending layers and WebRTC encoder limitations."""

import re

from .matrix import POLICY, ROWS, Cell

LIMITATIONS = ("bandwidth", "cpu", "none", "other")


def software_backend(key, name):
    """Apply the same software-only policy to a call and each transmitting RID."""
    if not isinstance(name, str) or name.strip().lower() in ("", "unknown", "n/a"):
        raise ValueError(f"missing {key} backend: {name!r}")
    if re.search(r"va[-_ ]?api|nvdec|nvenc|v4l2|videotoolbox|mediacodec|d3d11|cuda|qsv|dxva|hardware", name, re.I):
        raise ValueError(f"hardware {key} backend: {name!r}")


def verify(cell: Cell, manifest: dict) -> float | None:
    """Validate the offered layers and return the highest active WebRTC CPU percentage."""
    topology = ROWS[cell.adapter].topology
    if topology == "sfu":
        return simulcast(cell, section(manifest, "simulcast"))
    elif topology == "p2p":
        return cpu_percent(cell, manifest)
    elif topology == "relay":
        ladder(cell, manifest)


def cpu_percent(cell: Cell, layer: dict) -> float:
    """Use Chromium's four cumulative durations, even if the current reason changed."""
    durations = section(layer, "quality_limitation_durations")
    if (layer.get("quality_limitation_reason") not in LIMITATIONS
            or not all(number(durations.get(reason)) for reason in LIMITATIONS)):
        raise ValueError("invalid quality limitation observations")
    bandwidth, cpu, none, other = (durations[key] for key in LIMITATIONS)
    if cell.scenario == "clean" and cpu > 0:
        raise ValueError("CPU limitation on Clean")
    # Match the addition order in webrtc-stats.mjs for an exact cross-check.
    total = bandwidth + cpu + none + other
    if not number(total):
        raise ValueError("invalid quality limitation total")
    return 100 * cpu / total if total else 0.0


def simulcast(cell: Cell, observed: dict) -> float:
    """Allow only bandwidth-limited top rungs of a shaped uplink to stay dormant."""
    encodings = records(observed, "encodings")
    rids = names(encodings, "encodings", "rid")
    if len(rids) != 3:
        raise ValueError(f"expected 3 simulcast encodings, got {rids}")
    layers = records(observed, "layers")
    for source, found in (("sdp_rids", observed.get("sdp_rids")), ("sfu_rids", observed.get("sfu_rids")),
                          ("layers", names(layers, "layers", "rid"))):
        if not isinstance(found, list) or len(found) != 3 or any(rid not in found for rid in rids):
            raise ValueError(f"simulcast {source} {found} do not match encodings {rids}")
    if observed.get("sdp_video_codecs") != ["h264"]:
        raise ValueError("SDP negotiated a video codec other than h264")
    for entry in (*encodings, *layers):
        if entry.get("active") is not True:
            raise ValueError(f"inactive simulcast RID {entry['rid']}")
    scales = [entry.get("scale_resolution_down_by") for entry in encodings]
    if not all(number(scale) and scale > 0 for scale in scales) or not descending(scales):
        raise ValueError(f"simulcast encodings are not ordered lowest rung first: {scales}")

    # Encodings define the rung order, since getStats() does not promise one.
    layers = sorted(layers, key=lambda layer: rids.index(layer["rid"]))
    for layer in layers:
        if layer.get("codec") not in (None, "video/h264"):
            raise ValueError(f"unexpected codec on {layer['rid']}")
    percentages = [cpu_percent(cell, layer) for layer in layers]
    sending = [transmitted(layer, "rid") for layer in layers]
    active = [layer for layer, sent in zip(layers, sending) if sent]
    if not active:
        raise ValueError("no simulcast RID transmitted")
    if any(layer.get("codec") != "video/h264" for layer in active):
        raise ValueError("missing codec on a transmitting RID")
    encoders = [layer.get("encoder") for layer in active]
    for name in encoders:
        software_backend("encoder", name)
    if len(set(encoders)) != 1:
        raise ValueError(f"missing or inconsistent simulcast encoder: {encoders}")

    if cell.scenario == "clean" or cell.mode == "receiver":
        if not all(sending):
            raise ValueError("dormant simulcast RID on an unimpaired uplink")
        # Only checked here: Chromium zeroes the size of a rung that stops sending.
        heights = [layer.get("frame_height") for layer in layers]
        if not all(map(number, heights)) or not descending(heights[::-1]) or heights[-1] != 720:
            raise ValueError(f"simulcast heights do not ascend to 720: {heights}")
    elif not all(sending):
        if not descending(sending, strict=False):
            raise ValueError("dormant simulcast RID below a transmitting one")
        if not any(layer["quality_limitation_durations"]["bandwidth"] > 0 for layer in active):
            raise ValueError("dormant simulcast RID without bandwidth limitation")
    return max(pct for pct, sent in zip(percentages, sending) if sent)


def ladder(cell: Cell, manifest: dict):
    """Require the full catalog, and 720p delivery unless the link is impaired."""
    observed = section(manifest, "ladder")
    catalog = records(observed, "catalog_renditions")
    offered = names(catalog, "catalog_renditions", "name")
    codecs = [rendition.get("codec") for rendition in catalog]
    if not all(isinstance(codec, str) and codec.startswith(("avc1.", "avc3.")) for codec in codecs):
        raise ValueError(f"unexpected catalog codecs: {codecs}")
    sizes = [(rendition.get("width"), rendition.get("height")) for rendition in catalog]
    if (len(sizes) != 3 or not all(number(side) and side > 0 for size in sizes for side in size)
            or not all(descending(sides[::-1]) for sides in zip(*sizes)) or sizes[-1] != (1280, 720)):
        raise ValueError(f"catalog is not 3 renditions ascending to 1280x720: {sizes}")
    active = records(observed, "active_renditions")
    sent = names(active, "active_renditions", "name")
    if not active or not all(transmitted(rendition, "name") for rendition in active):
        raise ValueError("no transmitted bytes on an active rendition")
    if not set(sent) <= set(offered):
        raise ValueError(f"active renditions {sent} are not in the catalog {offered}")
    if cell.scenario == "clean" and offered[-1] not in sent:
        raise ValueError("1280x720 rendition inactive on clean")
    if cell.mode == "sender" and set(sent) != set(offered[:len(sent)]):
        raise ValueError("dormant relay rendition below a transmitting one")
    if cell.mode == "sender" and cell.scenario == "clean":
        # Both publishers sample once per second. The browser keeps reporting
        # while playout drains, when the camera has already stopped.
        seconds = int(POLICY["warmup_s"] + POLICY["duration_s"]["clean"])
        reports = records(manifest, "publisher_reports")
        if len(reports) < seconds:
            raise ValueError("publisher_reports do not cover the Clean clip")
        totals = {r["name"]: r["frames_sent"] for r in active}
        for name in offered[:2]:
            previous = 0
            for second, report in enumerate(reports[:seconds], 1):
                frames = section(section(report, "renditions"), name).get("frames")
                if type(frames) is not int or not previous < frames <= totals[name]:
                    raise ValueError(f"{name} invalid frame progress in publisher report {second}")
                previous = frames


def section(manifest, key):
    """Return an evidence object that this topology must report."""
    value = manifest.get(key)
    if not isinstance(value, dict):
        raise ValueError(f"missing {key} observations")
    return value


def records(observed, key):
    """Return a list of evidence objects."""
    value = observed.get(key)
    if not isinstance(value, list) or not all(isinstance(entry, dict) for entry in value):
        raise ValueError(f"missing {key}")
    return value


def names(entries, source, key):
    """Return each entry's identifier, rejecting blanks and duplicates."""
    found = [entry.get(key) for entry in entries]
    if not all(isinstance(name, str) and name for name in found) or len(set(found)) != len(found):
        raise ValueError(f"invalid {source} {key}s: {found}")
    return found


def number(value):
    """Accept a non-negative JSON number, which excludes booleans."""
    return type(value) in (int, float) and 0 <= value < float("inf")


def descending(values, strict=True):
    """Compare neighbors only, so callers reverse for ascending order."""
    return all(a > b or (not strict and a == b) for a, b in zip(values, values[1:]))


def transmitted(entry, key):
    """Whether media was sent, rejecting frames without bytes and the reverse."""
    frames, size = entry.get("frames_sent"), entry.get("bytes_sent")
    if type(frames) is not int or type(size) is not int or min(frames, size) < 0 or (frames > 0) != (size > 0):
        raise ValueError(f"inconsistent counters on {entry[key]}: {frames} frames, {size} bytes")
    return frames > 0
