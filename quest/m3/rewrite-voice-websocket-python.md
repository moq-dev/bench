# [M] Rewrite adapters/voice-websocket-tcp in Python

## Goal

Replace the 1,566-LoC Go+CGO `adapters/voice-websocket-tcp/` module with a
compact (~220-LoC) Python adapter serving both `ws-opus` (48 kHz mono 32 kbps
`libopus` `OPUS_APPLICATION_VOIP`) and `ws-pcm16` (24 kHz mono PCM16) over
TLS 1.3 `wss://`, eliminating a Go/CGO build step and making future
`voice-epoch-2` barge-in changes straightforward to audit.

## Plan

Decided 2026-12-24 (maintainer, `/quest-plan`):

- ✅ Rewrite `adapters/voice-websocket-tcp/` in Python using nixpkgs
  `websockets` + `ctypes` `libopus` (`OPUS_APPLICATION_VOIP`) + stdlib
  `ssl`/`AF_NETLINK`/`TCP_INFO` (rejected: merge into a shared Go module with
  `voice-webrtc-pion`; keep Go as-is). Using `libopus` directly preserves
  `OPUS_APPLICATION_VOIP` parity (avoiding `libav.js`'s `audio`-mode bias from
  [moq-dev/moq#13582](https://github.com/moq-dev/moq/issues/13582)) while
  deleting 1,300+ LoC, a hand-rolled Butterworth resampler, and a CI Go build.

Implementation steps:

- Add `ps.websockets` to `flake.nix`'s `devShells.default` Python environment.
- Extract a tiny shared `ctypes` `libopus` encode/decode wrapper (usable by both
  `voice-websocket-tcp` and `grader/voice/calibrate.py`'s `concealed_opus`)
  configured with `OPUS_APPLICATION_VOIP` at 32 kbps and 20 ms (960-sample)
  frames; use `ffmpeg`/`soxr` or a verified linear-phase resampler for
  `ws-pcm16` 48 kHz ↔ 24 kHz mono PCM16.
- Implement caller and agent roles over `wss://` (TLS 1.3 with out-of-band cert
  in `--control-dir`, subprotocol negotiation `voice.opus.48000` /
  `voice.pcm16.24000`, `Max-Latency-Ms` header echo, `AF_NETLINK`
  `RTMGRP_IPV4_IFADDR` address-change reconnect on `nat-rebind`, diagnostic
  `TCP_INFO` + `TCP_CONGESTION` in `adapter.json`, and `--tts-speed` chunk
  synthesis pacing).
- Delete `adapters/voice-websocket-tcp/{*.go,go.mod,go.sum,build}`, remove its
  `go build` step from `.github/workflows/bench.yml`, replace its `quest.toml`
  Go unit test with a fast Python unit test, and migrate its live test onto
  `adapters/voice_live.py`.
- Verify all `voice-epoch-1` scenarios (`clean`, `nat-rebind`, `cold-connect-*`,
  `tts-blackout-*`, `blackout-*`) pass Clean gates and anti-bypass checks, then
  run `just check` and `just ci`.

## Hosts

- linux - two-netns netem and `AF_NETLINK` tests run on Linux

## Related

- [Add 0.23 barge-in rows, post-interrupt wire bytes, and bump to voice-epoch-2](/quest/m2/voice-harness/barge-in-023.md) - benefits from a simpler WebSocket TCP adapter
