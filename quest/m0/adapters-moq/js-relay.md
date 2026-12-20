# [M] MoQ JS Relay adapter (@moq/publish -> moq-relay -> @moq/watch)

## Goal

Implement the MoQ JS Relay adapter (`adapters/moq-js-relay/`) running headless
Chromium `@moq/publish` → `moq-relay` → headless Chromium `@moq/watch` over
WebTransport (H.264 + Opus, idiomatic ABR ladder, zero bespoke rate
controllers), routing the impaired leg through `moq-shaper` with WebSocket
fallback disabled/voided, and emitting runtime-observed `adapter.json`.

## Plan

- Consume `@moq/publish` and `@moq/watch` from the pinned `moq` flake/checkout and `moq-relay` from `flake.nix` (`moq.packages.${system}.moq-relay`).
- Feed the harness-stamped 720p30 Y4M + 48 kHz WAV into sender Chromium and capture receiver Chromium's rendered canvas + WebAudio PCM tap with wall-clock presentation timestamps.
- Configure `@moq/publish` with idiomatic H.264 ABR ladder + Opus and `@moq/watch` with its default `"auto"` playout/ABR settings.
- Point the impaired peer at `moq-shaper` (UDP-only with certificate hash pin, failing loud if WebTransport does not connect so WebSocket fallback can never silently bypass the shaper).
- Emit `adapter.json` from live session/catalog/feedback stats (actual `webtransport` session, negotiated H.264 + Opus renditions, `moq` git SHA, and layer diagnostic metrics for attribution).
- Verify Clean baseline gate + sender/receiver impaired runs pass anti-bypass checks.

## Waiting

- moq-dev/moq: Forward a first-group skip a relay learns after its downstream join resolved ([moq-dev/moq#12640](https://github.com/moq-dev/moq/issues/12640)). Through `moq-relay` the viewer still trims the 80 ms Opus join warmup on every seed, leaving Clean audio coverage at 97.9–98.3%. Then bump the `moq` input and verify all three Clean seeds through the runner with automatic playout and both low-bandwidth directions.

## Related

- [moq-dev/bench#4](https://github.com/moq-dev/bench/issues/4) - parent MoQ adapters issue
