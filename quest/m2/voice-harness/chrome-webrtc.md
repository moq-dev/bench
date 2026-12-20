# [M] Voice AI Chrome WebRTC P2P Default and Tuned adapters

## Goal

Implement both the stock **Chrome WebRTC P2P Default** and **Chrome WebRTC P2P
Tuned** Voice AI adapters (`adapters/voice-webrtc-chrome/`) driving two
headless Chromium `libwebrtc` peers (Opus audio) through `linux tc netem` over the
orchestrator's dedicated two-netns media-only `veth`, requiring negotiated
`audio/red` + Opus `useinbandfec=1` as the Tuned floor while enabling and
logging Opus DRED and audio NACK whenever Chromium negotiates them in
`adapter.json`.

## Plan

Decided 2026-12-18 (maintainer, `/quest-import` on
[moq-dev/bench#9](https://github.com/moq-dev/bench/issues/9)): ✅ Chrome WebRTC
Tuned SDP contract requires negotiated `audio/red` + Opus `useinbandfec=1` as
the Tuned floor, and enables + logs Opus DRED and audio NACK whenever Chromium
negotiates them in `adapter.json` (rejected: hard-fail if Playwright Chromium
lacks DRED/NACK).

Implementation steps:

- **Two explicit rows sharing the headless Chromium harness:**
  - `webrtc-chrome-default`: stock `RTCPeerConnection` Opus defaults with zero
    custom SDP munging.
  - `webrtc-chrome-tuned`: explicitly negotiates `audio/red` + Opus
    `useinbandfec=1` (failing loud if either is absent in negotiated SDP or
    `getStats()`), requests Opus DRED and `rtcp-fb` audio NACK when supported
    by the pinned Playwright Chromium build, and records exact runtime booleans
    (`red`, `inband_fec`, `dred`, `audio_nack`) from live SDP + `getStats()` in
    `adapter.json`.
- **Anti-bypass & scenarios:**
  - Route ICE UDP deterministically through `linux tc netem` at the orchestrator's
    `--impairment-endpoint` over the dedicated two-netns media-only `veth` by
    rewriting remote SDP host candidate address and port to
    `--impairment-endpoint` so `rebind = true` exercises real WebRTC
    tuple-pinning / ICE behavior honestly.
  - Exercise Voice AI Clean baseline, uplink burst/blackout sweeps, downlink
    TTS bursts, mid-utterance IP-rebind, cold connect (`20/80/200 ms` RTT ICE +
    DTLS setup), and synthetic-RIR double-talk AEC via the live render-tap →
    RIR + fixed acoustic delay → virtual mic loop (capturing actual rendered
    far-end audio for `grader/voice/rir.py` ERLE scoring against stock
    `libwebrtc` AEC3).
- **Runtime manifest & verification:**
  - Populate `adapter.json` from live `RTCPeerConnection.getStats()` and
    negotiated SDP (selected candidate pair, Chromium version, Opus params,
    RED/FEC/DRED/NACK flags, `aec_mode`, bytes sent/received).
  - Verify Clean baseline gate + impaired runs pass `linux tc netem` anti-bypass
    verification.

## Hosts

- linux - `runner/voice/` routes UDP verification through the orchestrator's two-netns media-only `veth` harness

## Required

- [Voice AI anti-tamper orchestrator, impairment profiles, and Linux netem harness](/quest/m2/voice-harness/orchestrator.md) - Voice AI adapter CLI contract, `profiles/voice-epoch-1/`, and anti-bypass runner

## Related

- [moq-dev/bench#9](https://github.com/moq-dev/bench/issues/9) - parent Voice AI harness and contender matrix issue
- [Chrome WebRTC P2P adapter](/quest/m0/adapters-webrtc/chrome-p2p.md) - shared headless Chromium WebRTC capture and SDP candidate rewriting patterns
