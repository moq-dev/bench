# [M] MoQ JS Relay adapter (@moq/publish -> moq-relay -> @moq/watch)

## Goal

Implement the MoQ JS Relay adapter (`adapters/moq-js-relay/`) running headless
Chromium `@moq/publish` → `moq-relay` → headless Chromium `@moq/watch` over
WebTransport (H.264 + Opus, idiomatic ABR ladder, zero bespoke rate
controllers), executing under the runner's two-role Linux two-netns `veth` +
`tc netem` contract (`--role impaired|peer`) with WebSocket fallback
disabled/voided, and emitting runtime-observed `adapter.json` (including ABR
catalog ladder observations).

## Plan

- Consume `@moq/publish` and `@moq/watch` from the pinned `moq` flake/checkout and `moq-relay` from `flake.nix` (`moq.packages.${system}.moq-relay`).
- Feed the harness-stamped 720p30 Y4M + 48 kHz WAV into sender Chromium and capture receiver Chromium's decoded video + audio with wall-clock presentation timestamps and per-frame native dimensions (`timestamps.json["video"]`).
- Configure `@moq/publish` with idiomatic H.264 ABR ladder + Opus and `@moq/watch` with its default `"auto"` playout/ABR settings.
- Implement the runner's two-role Linux netns contract (`--role impaired|peer`, `--local-ip`, `--peer-ip`, `--control-dir`): host `moq-relay` and the unimpaired Chromium peer in `ns-peer` (`10.231.0.2` + clean loopback) and the impaired Chromium peer in `ns-impaired` (`10.231.0.1`), dialing `moq-relay` over WebTransport UDP with certificate hash pin (failing loud if WebTransport does not connect so WebSocket fallback can never bypass the impaired `veth`).
- Emit `adapter.json` from live session/catalog/feedback stats (actual `webtransport` session and `10.231.0.2` hop, negotiated H.264 + Opus renditions, runtime `ladder` catalog and active renditions, `moq` git SHA, and layer diagnostic metrics for attribution).
- Verify uniform steady-state Clean baseline gate, startup metrics, and sender/receiver impaired runs pass two-netns `tc netem` anti-bypass checks (`impairment.report.json`).

## Waiting

- Chrome: stable Chrome 159 ships `WebTransport.getStats()` send-rate estimates in `nixpkgs` `playwright-driver` (same upstream browser dependency as `moq-dev/moq`'s parked `browser-send-estimate.md`, so `@moq/publish` adapts on sender-impaired uplinks without experimental Chromium flags). Check: stock Chromium in `nix develop` reports non-empty send-rate `estimates` in `adapter.json` without `--enable-features=WebTransportStats`.

## Related

- [moq-dev/bench#4](https://github.com/moq-dev/bench/issues/4) - parent MoQ adapters issue
