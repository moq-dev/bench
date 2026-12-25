# [M] Rewrite adapters/voice-websocket-tcp in Python

## Goal

Replace the 1,566-LoC Go+CGO `adapters/voice-websocket-tcp/` module with a
compact (~220-LoC) Python adapter in `voice-epoch-2` serving both `ws-opus`
(48 kHz mono 32 kbps `libopus` `OPUS_APPLICATION_VOIP`) and `ws-pcm16` (24 kHz
mono PCM16) over TLS 1.3 `wss://`, preserving `voice-epoch-1` stack stability
while dropping a Go/CGO build step for `voice-epoch-2` onward.

## Plan

Decided 2026-12-24 (maintainer, `/quest-plan`):

- ✅ Rewrite `adapters/voice-websocket-tcp/` in Python using nixpkgs
  `websockets` + `ctypes` `libopus` (`OPUS_APPLICATION_VOIP`) + stdlib
  `ssl`/`AF_NETLINK`/`TCP_INFO` (rejected: merge into a shared Go module with
  `voice-webrtc-pion`; keep Go as-is). Using `libopus` directly preserves
  `OPUS_APPLICATION_VOIP` parity (avoiding `libav.js`'s `audio`-mode bias from
  [moq-dev/moq#13582](https://github.com/moq-dev/moq/issues/13582)) while
  deleting 1,300+ LoC, a hand-rolled Butterworth resampler, and a CI Go build.
- ✅ Hold the Go-to-Python swap for `voice-epoch-2` rather than changing the
  WebSocket contender mid-`voice-epoch-1` (rejected: move before `epoch-1`
  rehearsal; swap mid-`voice-epoch-1` with a note; drop the rewrite). Keeping
  all `voice-epoch-1` runs on the same Go stack preserves month-to-month
  comparability across the first epoch.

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
  `TCP_INFO` + `TCP_CONGESTION` in `adapter.json`, `--tts-speed` chunk
  synthesis pacing, and `voice-epoch-2` barge-in interruption flow).
- Delete `adapters/voice-websocket-tcp/{*.go,go.mod,go.sum,build}`, remove its
  `go build` step from `.github/workflows/bench.yml`, replace its `quest.toml`
  Go unit test with a fast Python unit test, and migrate its live test onto
  `adapters/voice_live.py`.
- Verify all `voice-epoch-2` scenarios (`clean`, `nat-rebind`, `cold-connect-*`,
  `tts-blackout-*`, `blackout-*`, and `barge-in`) pass Clean gates and
  anti-bypass checks before the first `voice-epoch-2` publication, then run
  `just check` and `just ci`.

## Hosts

- linux - two-netns netem and `AF_NETLINK` tests run on Linux

## Required

- [Publish the first Voice run on bench.moq.dev/voice](/quest/m2/voice-site-and-schedule.md) - keeps `voice-epoch-1` launch on the existing Go stack
- [Add 0.23 barge-in rows, post-interrupt wire bytes, and bump to voice-epoch-2](/quest/m2/voice-harness/barge-in-023.md) - lands the Go-to-Python swap on `voice-epoch-2` instead of mid-`voice-epoch-1`
