# [M] mediasoup SFU WebRTC adapter

## Goal

Implement the mediasoup SFU adapter (`adapters/webrtc-mediasoup-sfu/`) running
headless Chromium ↔ local mediasoup C++ SFU ↔ headless Chromium with H.264
simulcast + Opus, routing the impaired peer's single-port UDP WebRTCServer
through `moq-shaper`, and emitting runtime-observed `adapter.json`.

## Plan

- Pin `mediasoup` + `mediasoup-client` under `adapters/webrtc-mediasoup-sfu/` (with any required Nix build inputs in `flake.nix`), configured with `worker.createWebRtcServer` on a single UDP port so the impaired leg traverses `moq-shaper` cleanly while the unimpaired leg stays clean.
- Configure idiomatic 3-rung H.264 simulcast + Opus on sender Chromium and standard mediasoup consumer layer selection on receiver Chromium (zero bespoke bench-only rate controllers).
- Emit `adapter.json` from Chromium `getStats()` + mediasoup server stats/version (confirming `webrtc-udp`, H.264 + Opus, simulcast layers, selected candidate hitting `moq-shaper`).
- Verify Clean baseline gate + sender/receiver impaired runs pass anti-bypass checks.

## Required

- [Dual 1:1 network impairment suite and anti-tamper orchestrator](/quest/m0/orchestrator.md) - runner interface, `moq-shaper` wiring, and `adapter.json` validator

## Related

- [moq-dev/bench#5](https://github.com/moq-dev/bench/issues/5) - parent WebRTC adapters issue
