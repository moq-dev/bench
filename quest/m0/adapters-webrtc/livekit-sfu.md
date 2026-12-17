# [M] LiveKit SFU WebRTC adapter

## Goal

Implement the LiveKit SFU adapter (`adapters/webrtc-livekit-sfu/`) running
headless Chromium ↔ local LiveKit Go SFU ↔ headless Chromium with H.264
simulcast + Opus, routing the impaired peer's single-port UDP mux through
`moq-shaper`, and emitting runtime-observed `adapter.json`.

## Plan

- Package/pin `livekit-server` in `flake.nix` and configure single-port UDP mux (`rtc.udp_port`) + isolated loopback so the impaired leg (sender or receiver) deterministically traverses `moq-shaper` while the clean leg connects directly.
- Drive sender and receiver Chromium using `livekit-client` with idiomatic 3-rung H.264 simulcast + Opus (no bespoke external rate controller).
- Emit `adapter.json` from Chromium `getStats()` + LiveKit server version (confirming `webrtc-udp`, H.264 + Opus, simulcast active, selected candidate hitting `moq-shaper`).
- Verify Clean baseline gate + sender/receiver impaired runs pass anti-bypass checks.

## Required

- [Dual 1:1 network impairment suite and anti-tamper orchestrator](/quest/m0/orchestrator.md) - runner interface, `moq-shaper` wiring, and `adapter.json` validator

## Related

- [moq-dev/bench#5](https://github.com/moq-dev/bench/issues/5) - parent WebRTC adapters issue
