"""Run a MoQ JS page in Chromium as one role of a call, for every row with a browser end."""

import sys
from pathlib import Path

from evidence import encoded, estimates

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
from chromium import browser  # noqa: E402
from chromium.browser import leave, parse, save  # noqa: E402,F401


def browse(args, host, server, work, ladder):
    """Run the page against this server. Return what it observed, and decoded_sizes if it received."""
    websocket = args.transport == "websocket-tcp"
    if websocket:
        host = args.peer_ip if args.role == "impaired" else "127.0.0.1"
    port = server["web_port"] if websocket else server["port"]
    return browser.browse(args, HERE / "driver.mjs", work, endpoint=f"{host}:{port}",
                          pin=server["pin"], ladder=ladder)


def sent(args, observed):
    """Describe the publisher's encoders."""
    reports = observed["reports"]
    manifest = {"encoder": observed["encoder"], "estimates": estimates(reports), "publisher_reports": reports,
                "audio_bitrate_bps": reports[-1]["renditions"]["audio"]["bitrate"], "opus_mode": None}
    return manifest | ({"encoded_bytes": {"up": encoded(reports[-1])}} if args.mode == "sender" else {})


def received(args, observed, decoded, work):
    """Write the capture and describe the subscriber."""
    # The player renders at the speaker's rate.
    save(args, work, observed["timestamps"], observed["sampleRate"])
    codecs = observed["codecs"]
    result = {"decoder": observed["decoder"], "audio_decoder": observed["audioDecoder"],
              "video_codec": "h264" if codecs["video"].startswith(("avc1.", "avc3.")) else codecs["video"],
              "h264_profile": codecs["video"].partition(".")[2].lower(),
              "audio_codec": codecs["audio"], "decoded_sizes": decoded,
              "player": observed["player"], "receiver": {"presentation": observed["presentation"]}}
    if "latency_budget" in observed:
        result["latency_budget"] = observed["latency_budget"]
    return result
