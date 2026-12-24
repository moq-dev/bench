# [M] MoQ Native Direct and MoQ Native Relay adapters

## Goal

Implement the 2 pure-Rust v1 MoQ Native A/V adapters driving the exact shipped
`nix build` `moq` and `moq-relay` binaries (`moq import raw
--video-file/--audio-file` and `moq play --output-video/--output-audio`, using
pure-Rust `kodecs-h264` software H.264 on GPU-less hosts, never `openh264`):

1. **MoQ Native Direct (`moq-native-direct`):** `moq --listen` ↔
   `moq --connect` over direct QUIC (zero relay hop, single adaptive encoder).
2. **MoQ Native Relay (`moq-native-relay`):** `moq --connect` → `moq-relay` →
   `moq --connect` (idiomatic ABR ladder via `--rendition`).

## Plan

Decided 2026-12-23 (maintainer, `/quest-run`, following `/quest-advice`):

- ✅ Split pure-Rust MoQ Native Direct + Relay out of the former
  `native-and-js-direct.md` quest so they do not wait on `js-relay.md` or
  Chrome 159 `WebTransport.getStats()` send-rate estimates (rejected: keeping
  pure-Rust QUIC rows coupled to browser WebTransport). Both `moq import raw`
  and `moq play --output-video/--output-audio` are already present in the
  pinned `moq` binary on `main`.

Implementation steps:

- Wire both `moq-native-direct` and `moq-native-relay` purely through the
  shipped `moq` and `moq-relay` binaries in `flake.nix` (zero custom bench-only
  MoQ code or rate controllers; pure-Rust `kodecs-h264` on GPU-less hosts).
- Implement the runner's verified two-role Linux two-netns `veth` + `tc netem`
  contract (`--role impaired|peer`, `--local-ip`, `--peer-ip`, `--control-dir`,
  writing `origin.json` in `CLOCK_MONOTONIC` ms as frame 0 starts; for Relay,
  host `moq-relay` bound on `10.231.0.2` in `ns-peer` plus the unimpaired peer
  over `ns-peer`'s clean loopback).
- Emit structured `timestamps.json["video"]` (`[{capture_ms, width, height}]`)
  matching `adapter.json["decoded_sizes"]`.
- Populate `adapter.json` from live `moq play --metrics` / runtime session
  inspection (verifying QUIC transport, `10.231.0.1`/`10.231.0.2` hop, H.264 +
  Opus, `kodecs-h264`/hardware backend, `moq` git SHA, runtime `ladder` catalog
  and active renditions for `moq-native-relay` per `runner/simulcast.py`, and
  layer diagnostics).
- Add unit and live tests registered in `quest.toml`, and verify both rows pass
  the uniform steady-state Clean baseline gates (3 seeds), first-class startup
  metrics, and sender/receiver impaired runs (`low-bw` and a dynamic step such
  as `cellular-step`) through `python3 -m runner` with `impairment.report.json`
  anti-bypass verification.

## Hosts

- linux - `m0` runner uses unprivileged two-netns `veth` + `tc netem`

## Related

- [moq-dev/bench#4](https://github.com/moq-dev/bench/issues/4) - parent MoQ adapters issue
- [MoQ JS Direct adapter](/quest/m0/adapters-moq/js-direct.md) - sibling quest split from `native-and-js-direct.md`
