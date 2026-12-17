# [M] Chrome WebRTC P2P adapter

## Goal

Implement the Chrome WebRTC P2P adapter (`adapters/webrtc-chrome-p2p/`) driving
two headless Chromium peers (`libwebrtc`, H.264 + Opus, single adaptive
encoder) with SDP host candidates rewritten onto `moq-shaper` over isolated
loopback, capturing black-box rendered video/audio and emitting a runtime
`adapter.json` populated from WebRTC `getStats()`.

## Plan

- Inject the harness-stamped Y4M + WAV into sender Chromium (`--use-file-for-fake-video-capture` / `--use-file-for-fake-audio-capture` or MediaStream canvas/AudioContext paced cleanly) and capture rendered canvas frames + WebAudio PCM tap on receiver Chromium with wall-clock presentation timestamps.
- Negotiate H.264 (`setCodecPreferences`) + Opus only; fail loud if `getStats()` reports any other codec.
- Route ICE UDP deterministically through `moq-shaper` by rewriting the remote SDP host candidate port to `moq-shaper`'s listen port and binding isolated loopback addresses so direct bypass is impossible.
- Populate `adapter.json` directly from `RTCPeerConnection.getStats()` (selected candidate pair, negotiated codecs, encoder/decoder implementations, Chromium version, bytes sent/received).
- Verify Clean baseline gate + one impaired profile (both sender and receiver impaired) pass anti-bypass checks.

## Required

- [Dual 1:1 network impairment suite and anti-tamper orchestrator](/quest/m0/orchestrator.md) - runner interface, `moq-shaper` wiring, and `adapter.json` validator

## Related

- [moq-dev/bench#5](https://github.com/moq-dev/bench/issues/5) - parent WebRTC adapters issue
