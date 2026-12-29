"""Build one endpoint's adapter.json from its live session observations."""


def codec(observed):
    """Name the live RTP media codec."""
    name = observed["mimeType"].lower().removeprefix("audio/")
    if name != "opus":
        raise ValueError(f"unexpected live codec {observed}")
    return name


def build(adapter, role, endpoint, interface, result):
    live, pairs = result["live"], [item["pair"] for item in result["pairs"]]
    caller = role == "caller"
    sent, received = live["sent"], live["received"]
    name, = {codec(live["codec"][way]) for way in ("send", "receive")}
    features = {key: result["features"][key] for key in ("red", "inband_fec", "dred", "audio_nack")}
    # A description only offers FEC. The live codecs in both directions carry it.
    features["inband_fec"] = features["inband_fec"] and all(
        "useinbandfec=1" in (live["codec"][way].get("sdpFmtpLine") or "").split(";") for way in ("send", "receive"))
    # Chromium reports the codec inside RED, never RED itself. Inspect the
    # encoded RTP payload so bandwidth-probing padding cannot dilute the proof.
    red_media = result.get("red_media")
    if red_media is None:
        # Stock calls do not attach an encoded transform. Their negotiated
        # feature flag is still a live observation from both SDP descriptions.
        red_media = {}
        if adapter == "webrtc-chrome-tuned":
            features["red"] = False
    else:
        media_packets = red_media.get("media_packets", 0)
        redundant_packets = red_media.get("redundant_packets", 0)
        if (red_media.get("error") or red_media.get("malformed_packets") or
                not media_packets or not redundant_packets or not red_media.get("redundant_blocks") or
                2 * redundant_packets < media_packets):
            features["red"] = False
    if adapter == "webrtc-chrome-tuned" and not (features["red"] and features["inband_fec"]):
        raise ValueError("Chromium did not send RED with in-band FEC")
    target = (1000 * received["jitterBufferTargetDelay"] / received["jitterBufferEmittedCount"]
              if received["jitterBufferEmittedCount"] else 0)
    detected = next((state["monotonic_ms"] for state in result.get("states", ())
                     if state.get("state") in ("disconnected", "failed")), None)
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
        # jitterBufferTarget sets a minimum playout floor only, never a skip cap.
        # Report the live RTCRtpReceiver.jitterBufferTarget readback as min_latency_ms,
        # and keep the cumulative adaptive average in jitter_buffer_target_delay_ms.
        "min_latency_ms": None if result["applied"] is None else round(result["applied"]),
        "max_latency_ms": None,
        "jitter_buffer_target_ms": result["applied"],
        "jitter_buffer_target_delay_ms": target,
        "buffer_wait_ms": result["buffer_wait_ms"],
        "bitrate_bps": round(sent["targetBitrate"]),
        "opus_mode": None,
        "encoder_backend": "libwebrtc " + live["codec"]["send"]["mimeType"],
        "decoder_backend": "libwebrtc " + live["codec"]["receive"]["mimeType"],
        "sdp_features": features,
        "red_media": red_media,
        "opus_fmtp": result["features"]["opus_fmtp"],
        "codecs": live["codec"],
        "versions": {"chromium": result["chromium"]},
		"encoded_bytes": {"up" if caller else "down": (
			result["encoded_bytes"] if caller or result.get("recovered", True) else 0
		)},
        "received_bytes": result["received_bytes"],
        "media_interface": interface,
        "hop_history": result["pairs"],
        "ice_restarts": result["restarts"],
        "renegotiated": result["renegotiated"],
        "aec_mode": aec_mode(result.get("settings")),
        "capture_settings": result.get("settings"),
        "signaling": result["signaling"],
        "states": result["states"],
        "trace": result["trace"],
        "clock_rtt_ms": result["clock_rtt_ms"],
        "settle_ms": result["settle_ms"],
        "presentation": result.get("presentation"),
        "rebind_detected_ms": detected,
    }
    if "room" in result:
        data["room"] = result["room"]
    if caller:
        if pairs[0]["remote"] != endpoint:
            raise ValueError(f"ICE selected {pairs[0]} instead of {endpoint}")
        data["hop"] = data["ice_pair"] = pairs[0]
        data["connect_ms"] = result["connect_ms"]
    else:
        # Every ICE restart binds a fresh agent socket. The first is the target.
        data["local"] = result["local"][0]
        data["tts_handoff_ms"] = result["tts_handoff_ms"]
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
