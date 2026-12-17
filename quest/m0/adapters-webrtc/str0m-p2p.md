# [M] str0m WebRTC P2P adapter

## Goal

Implement the native Rust `str0m` WebRTC P2P adapter
(`adapters/webrtc-str0m-p2p/`) with H.264 + Opus and `str0m`'s built-in BWE/GCC
feedback, routed over single-port UDP through `moq-shaper`, reading harness
Y4M/WAV and writing decoded Y4M/WAV + runtime-observed `adapter.json`.

## Plan

- Add Rust toolchain to `flake.nix` (following `quest/nixpkgs` and restoring `mbx`'s Cargo shim in `shellHook` per `repo-settings` and `AGENTS.md`).
- Implement `str0m` sender + receiver using `str0m`'s built-in BWE estimate to adapt a single H.264 encoder (using `kodecs-h264` once live retuning lands, or standard software H.264 encoder without `openh264` if needed — note exact encoder backend in `adapter.json`) + Opus audio over a single UDP socket routed through `moq-shaper`.
- Emit `adapter.json` from live `str0m` session state (negotiated codecs, ICE pair pointing at `moq-shaper`, pinned `Cargo.lock` `str0m` version, bytes sent/received).
- Verify Clean baseline gate + sender/receiver impaired runs pass anti-bypass checks.

## Required

- [Dual 1:1 network impairment suite and anti-tamper orchestrator](/quest/m0/orchestrator.md) - runner interface, `moq-shaper` wiring, and `adapter.json` validator

## Related

- [moq-dev/bench#5](https://github.com/moq-dev/bench/issues/5) - parent WebRTC adapters issue
