"""Build one endpoint's adapter.json from its live session observations."""


def codec(observed):
    """Name the live RTP media codec."""
    name = observed["mimeType"].lower().removeprefix("audio/")
    if name != "opus":
        raise ValueError(f"unexpected live codec {observed}")
    return name


def max_latency(result, budget, target):
    """Return the budget the live receiver ran at.

    WebRTC has no playout cap, so late audio plays late and is scored that way.
    A tuned receiver reports the target its jitter buffer really aimed for over
    the call. Stock Chromium takes no budget and only accepts the scenario's.
    """
    return budget if result["applied"] is None else round(target)


def build(adapter, role, budget, endpoint, interface, version, result):
    live, pairs = result["live"], [item["pair"] for item in result["pairs"]]
    caller = role == "caller"
    sent, received = live["sent"], live["received"]
    name, = {codec(live["codec"][way]) for way in ("send", "receive")}
    features = {key: result["features"][key] for key in ("red", "inband_fec", "dred", "audio_nack")}
    # A description only offers FEC. The live codecs in both directions carry it.
    features["inband_fec"] = features["inband_fec"] and all(
        "useinbandfec=1" in (live["codec"][way].get("sdpFmtpLine") or "").split(";") for way in ("send", "receive"))
    # Chromium reports the codec inside RED, never RED itself. Its receiver
    # discards every redundant copy it does not need, which stock Opus has none of.
    if features["red"] and 2 * received["packetsDiscarded"] < received["packetsReceived"]:
        features["red"] = False
    if adapter == "webrtc-chrome-tuned" and not (features["red"] and features["inband_fec"]):
        raise ValueError("Chromium did not send RED with in-band FEC")
    target = 1000 * received["jitterBufferTargetDelay"] / received["jitterBufferEmittedCount"]
    waits = result["playout_delay_ms"]
    data = {
        "adapter": adapter,
        "mode": "sender" if caller else "agent",
        "topology": "p2p",
        "transport": "webrtc-udp",
        "codec": name,
        "negotiated_codec": name,
        "sample_rate_hz": live["codec"]["send"]["clockRate"],
        # Capture rejects any decoded block that is not mono.
        "channels": 1,
        "max_latency_ms": max_latency(result, budget, target),
        "jitter_buffer_target_ms": result["applied"],
        "jitter_buffer_target_delay_ms": target,
        "playout_delay_ms": waits,
        "max_playout_delay_ms": max(waits),
        "over_budget_intervals": sum(wait > budget for wait in waits),
        "bitrate_bps": round(sent["targetBitrate"]),
        "encoder_backend": "libwebrtc " + live["codec"]["send"]["mimeType"],
        "decoder_backend": "libwebrtc " + live["codec"]["receive"]["mimeType"],
        "sdp_features": features,
        "opus_fmtp": result["features"]["opus_fmtp"],
        "codecs": live["codec"],
        "versions": {"chromium": version},
        "encoded_bytes": {"up" if caller else "down": sent["bytesSent"]},
        "received_bytes": received["bytesReceived"],
        "media_interface": interface,
        "hop_history": result["pairs"],
        "ice_restarts": result["restarts"],
        "renegotiated": result["renegotiated"],
        "aec_mode": aec_mode(result.get("settings")),
        "states": result["states"],
        "trace": result["trace"],
        "clock_rtt_ms": result["clock_rtt_ms"],
        "settle_ms": result["settle_ms"],
        "audio_output_ms": result.get("audio_output_ms"),
    }
    if caller:
        if pairs[0]["remote"] != endpoint:
            raise ValueError(f"ICE selected {pairs[0]} instead of {endpoint}")
        data["hop"] = data["ice_pair"] = pairs[0]
        data["connect_ms"] = result["connect_ms"]
    else:
        # Every ICE restart binds a fresh agent socket. The first is the target.
        data["local"] = result["local"][0]
        if pairs[0]["local"] != data["local"]:
            raise ValueError(f"ICE left the announced socket: {pairs[0]}")
        peers = [pair["remote"] for pair in pairs]
        data["peer_history"] = [peer for i, peer in enumerate(peers) if peer != (peers[i - 1] if i else None)]
    return data


def aec_mode(settings):
    """Name the live microphone processing, or its absence on a synthetic track."""
    if settings is None:
        return "none"
    active = [key for key in ("echoCancellation", "noiseSuppression", "autoGainControl") if settings.get(key)]
    return "libwebrtc-aec3 " + "+".join(active) if "echoCancellation" in active else "off"
