# [S] MoQ JS Direct adapter (asymmetric browser <-> Rust server)

## Goal

Implement the asymmetric browser↔server **MoQ JS Direct** (`moq-js-direct`) v1
A/V adapter with zero relay hop, combining the shared Chromium
`@moq/publish`/`@moq/watch` harness with the shipped Rust `moq` binary
(`kodecs-h264` software H.264 on GPU-less hosts, never `openh264`):

- Clean + sender-impaired: Chromium `@moq/publish` → Rust `moq --listen play`.
- Clean + receiver-impaired: Rust `moq --listen import raw` (with inbound
  `--listen` bandwidth adaptation) → Chromium `@moq/watch`.

## Plan

Decided 2026-12-23 (maintainer, `/quest-run`, following `/quest-advice`):

- ✅ Split `js-direct.md` from `native.md` so pure-Rust MoQ Native Direct +
  Relay proceed immediately while `moq-js-direct` keeps its dependencies on
  `js-relay.md` and stable Chrome 159 `WebTransport.getStats()` send-rate
  estimates (preserving shipping-Chrome parity with WebRTC).

Implementation steps:

- Reuse the shared Chromium `@moq/publish`/`@moq/watch` capture harness from
  `js-relay.md` and the shipped `moq` CLI conventions from `native.md` (zero
  custom bench-only MoQ code or rate controllers).
- Implement the runner's two-role Linux two-netns `veth` + `tc netem` contract
  (`--role impaired|peer`, `--local-ip`, `--peer-ip`, `--control-dir`,
  `origin.json` in `CLOCK_MONOTONIC` ms) with WebSocket fallback
  disabled/voided.
- Label `topology: "direct-browser-server"` in `adapter.json` and populate all
  fields from live `moq play --metrics` and browser WebTransport session stats
  (H.264 + Opus, `kodecs-h264`/hardware backend, `moq` git SHA, `estimates`
  non-empty, `decoded_sizes` matching `timestamps.json["video"]`).
- Verify uniform steady-state Clean baseline gates (3 seeds), startup metrics,
  and sender/receiver impaired runs pass `impairment.report.json` anti-bypass
  verification.

## Hosts

- linux - `m0` runner uses unprivileged two-netns `veth` + `tc netem`

## Required

- [MoQ JS Relay adapter (@moq/publish -> moq-relay -> @moq/watch)](/quest/m0/adapters-moq/js-relay.md) - shared Chromium `@moq/publish` and `@moq/watch` capture harnesses
- [MoQ Native Direct and MoQ Native Relay adapters](/quest/m0/adapters-moq/native.md) - shared headless `moq` CLI A/V I/O conventions

## Waiting

- Chrome: stable Chrome 159 ships `WebTransport.getStats()` send-rate estimates in `nixpkgs` `playwright-driver` (same upstream browser dependency as `js-relay.md` and `moq-dev/moq`'s parked `browser-send-estimate.md`, so `@moq/publish` adapts on sender-impaired uplinks without experimental Chromium flags). Check: stock Chromium in `nix develop` reports non-empty send-rate `estimates` in `adapter.json` without `--enable-features=WebTransportStats`.

## Related

- [moq-dev/bench#4](https://github.com/moq-dev/bench/issues/4) - parent MoQ adapters issue
