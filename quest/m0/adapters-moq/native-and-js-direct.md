# [M] MoQ Native (Direct + Relay) and MoQ JS Direct adapters

## Goal

Implement the remaining 3 v1 MoQ adapters driving the exact shipped `nix build`
`moq` binary (`moq import capture --video-file/--audio-file` and `moq play
--output-video/--output-audio`, using `kodecs-h264` software H.264 on GPU-less
hosts, never `openh264`):

1. **MoQ Native Direct:** `moq --listen` ↔ `moq --connect` over direct QUIC
   (zero relay hop, single adaptive encoder).
2. **MoQ Native Relay:** `moq --connect` → `moq-relay` → `moq --connect`
   (idiomatic ABR ladder via `--rendition`).
3. **MoQ JS Direct (asymmetric browser↔server, zero relay hop):**
   - Clean + sender-impaired: Chromium `@moq/publish` → Rust `moq --listen play`.
   - Clean + receiver-impaired: Rust `moq --listen import capture` (with inbound
     `--listen` bandwidth adaptation) → Chromium `@moq/watch`.

## Plan

- Bump the `moq` flake input once `moq-dev/moq`'s `cli-headless-av-io.md` (and
  its prerequisites `watch-crate.md` + `kodecs-h264-backend.md`) land on `main`.
- Wire each adapter purely through the shipped `moq`, `moq-relay`, and Chromium
  `@moq/publish`/`@moq/watch` surfaces (zero custom bench-only MoQ code or rate
  controllers).
- Clearly label MoQ JS Direct as asymmetric browser↔server direct in
  `adapter.json` (`topology: "direct-browser-server"`).
- Populate `adapter.json` directly from `moq play --metrics` runtime manifests
  and browser session stats (verifying QUIC/WebTransport, H.264 + Opus,
  `kodecs-h264`/hardware backend, `moq` git SHA, and layer diagnostics).
- Verify all 3 rows pass Clean baseline gates and sender/receiver impaired runs
  with `moq-shaper` anti-bypass verification.

## Required

- [Dual 1:1 network impairment suite and anti-tamper orchestrator](/quest/m0/orchestrator.md) - runner interface, `moq-shaper` wiring, and `adapter.json` validator
- [MoQ JS Relay adapter (@moq/publish -> moq-relay -> @moq/watch)](/quest/m0/adapters-moq/js-relay.md) - shared Chromium `@moq/publish` and `@moq/watch` capture harnesses reused by MoQ JS Direct

## Waiting

- moq-dev/moq: `cli-headless-av-io.md` (and its prerequisites `watch-crate.md` + `kodecs-h264-backend.md`) landed on `moq-dev/moq` `main` (planned in [moq-dev/moq#12429](https://github.com/moq-dev/moq/pull/12429)). Check: `nix run github:moq-dev/moq#moq -- import capture --help` lists `--video-file` and `--audio-file`, and `nix run github:moq-dev/moq#moq -- play --help` lists `--output-video` and `--output-audio`.

## Related

- [moq-dev/bench#4](https://github.com/moq-dev/bench/issues/4) - parent MoQ adapters issue
