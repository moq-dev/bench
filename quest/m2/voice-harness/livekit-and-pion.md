# [M] Voice AI LiveKit SFU and Go Pion WebRTC adapters

## Goal

Implement the `voice-epoch-1` **LiveKit SFU** (headless Chromium ↔ local
LiveKit Go SFU ↔ local agent) and **Go Pion WebRTC** (native Go Pion server
stack matching OpenAI's server stack) Voice AI adapters
(`adapters/voice-webrtc-livekit/` and `adapters/voice-webrtc-pion/`)
transporting Opus over single-port UDP mux through `linux tc netem` with
runtime-observed `adapter.json`.

## Plan

- **LiveKit SFU (`adapters/voice-webrtc-livekit/`):**
  - Drive headless Chromium caller (`livekit-client`) ↔ pinned local
    `livekit-server` SFU (single-port `rtc.udp_port` bound to the `veth`
    address and routed through `linux tc netem` at `--impairment-endpoint` over the
    dedicated two-netns media-only `veth`) ↔ controlled local agent endpoint
    (no Pipecat, no LiveKit Cloud).
  - Exercise Voice AI Clean baseline, uplink bursts, downlink TTS burst,
    mid-utterance UDP IP-rebind, cold connect, and browser synthetic-RIR AEC
    via the live render-tap → RIR + fixed acoustic delay → virtual mic loop
    (capturing actual rendered far-end audio for `grader/voice/rir.py` ERLE
    scoring).
  - Populate `adapter.json` from live Chromium `getStats()` + pinned
    `livekit-server` version (selected candidate pair hitting `linux tc netem`,
    negotiated Opus, bytes sent/received).
- **Go Pion WebRTC (`adapters/voice-webrtc-pion/`):**
  - Drive native Go Pion WebRTC (`pion/webrtc` + `ice.NewUDPMuxDefault` on a
    single fixed UDP port bound to the `veth` address and routed through
    `linux tc netem` at `--impairment-endpoint` over the dedicated two-netns
    media-only `veth`) transporting Opus with Pion's stock congestion control /
    NACK / RTCP interceptors (zero bespoke bench-only hacks).
  - Exercise Voice AI Clean baseline, uplink bursts, downlink TTS burst,
    mid-utterance UDP IP-rebind, and cold connect.
  - Populate `adapter.json` from live Pion ICE/track state and pinned `go.mod`
    version.
- Verify both rows pass Voice AI Clean baseline gates and `linux tc netem`
  anti-bypass verification.

## Hosts

- linux - `runner/voice/` routes UDP verification through the orchestrator's two-netns media-only `veth` harness

## Required

- [Fix Voice AI grader fairness for Opus VOIP, WSOLA, AEC pre-speech echo, and 24 kHz downlink ViSQOL](/quest/m2/voice-grader/fair-voice-grader.md) - fixes #57 (Opus `voip` and NetEq WSOLA Clean speech coverage) and #58 (causal AEC pre-speech echo grading) so LiveKit SFU and Pion can pass unmodified Clean and AEC gates

## Related

- [moq-dev/bench#9](https://github.com/moq-dev/bench/issues/9) - parent Voice AI harness and contender matrix issue
- [LiveKit SFU WebRTC adapter](/quest/m0/adapters-webrtc/livekit-sfu.md) - shared local `livekit-server` Nix pin and single-port UDP mux wiring
