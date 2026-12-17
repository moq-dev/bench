# [M] Pion WebRTC P2P adapter

## Goal

Implement the native Go Pion WebRTC P2P adapter (`adapters/webrtc-pion-p2p/`)
with H.264 + Opus and Pion's built-in GCC congestion control interceptor,
routed over single-port UDP mux through `moq-shaper`, reading harness Y4M/WAV
and writing decoded Y4M/WAV + runtime-observed `adapter.json`.

## Plan

- Add Go toolchain to `flake.nix` (`devShells.default`, keeping `nixpkgs.follows = "quest/nixpkgs"`).
- Implement Pion sender + receiver with Pion's standard GCC interceptor (`pion/interceptor/pkg/cc` + `gcc`) driving a live adaptive H.264 encoder (no bespoke bench-only frame dropper) and Opus audio, using `ice.NewUDPMuxDefault` on a single fixed port routed through `moq-shaper`.
- Emit `adapter.json` from runtime Pion state (negotiated H.264/Opus payloads, selected ICE candidate pair hitting `moq-shaper`, pinned `go.mod` Pion version, bytes sent/received).
- Verify Clean baseline gate + sender/receiver impaired runs pass anti-bypass checks.

## Required

- [Dual 1:1 network impairment suite and anti-tamper orchestrator](/quest/m0/orchestrator.md) - runner interface, `moq-shaper` wiring, and `adapter.json` validator

## Related

- [moq-dev/bench#5](https://github.com/moq-dev/bench/issues/5) - parent WebRTC adapters issue
