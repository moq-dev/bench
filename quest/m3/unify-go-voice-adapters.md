# [S] Extract shared Go Voice adapter kit for Pion and WebSocket-TCP

## Goal

Eliminate the duplicated CGo `libopus` codec bindings, canonical 48 kHz mono
WAV/JSON/monotonic-clock I/O, Linux Netlink IPv4 address-change watcher, and
CLI parsing across `adapters/voice-webrtc-pion/` and
`adapters/voice-websocket-tcp/` by consolidating both onto one Go module
(`adapters/go.mod`), a shared `adapters/voicekit/` package, and the existing
`adapters/voice_session.py` JSON config launcher — without changing any wire
framing, audio pacing, or emitted Voice manifest schema.

## Plan

Verified Go adapter duplication on `main`:

- **Duplicated CGo `libopus` wrapper & pin extraction**:
  `adapters/voice-webrtc-pion/codec.go` and
  `adapters/voice-websocket-tcp/codec.go` carry separate copies of the exact
  same `#cgo pkg-config: opus` C helpers (`set_bitrate`, `get_bitrate`,
  `get_application`), 48 kHz / 960-sample / 32 kbps `OPUS_APPLICATION_VOIP`
  encoder/decoder setup, and `voip`/`audio` readback. This copy-paste drift
  already caused `voice-webrtc-pion` to omit `go` and `libopus` version pins
  that `voice-websocket-tcp` reports.
- **Duplicated WAV, monotonic clock, event JSONL, and JSON helpers**:
  `adapters/voice-webrtc-pion/{playout.go,main.go}` and
  `adapters/voice-websocket-tcp/{media.go,session.go}` duplicate byte-identical
  48 kHz mono PCM16 `wavHeader`/`readWAV`/`writeWAV`, `block{Sample, At}`,
  `writeJSON`, `CLOCK_MONOTONIC` timestamp helpers, and JSONL `events_out`
  appending.
- **Duplicated Linux Netlink rebind watcher & interface lookup**:
  `adapters/voice-webrtc-pion/{main.go:watchAddr,peer.go:interfaceOf}` and
  `adapters/voice-websocket-tcp/{caller.go:watch,session.go:interfaceOf}`
  duplicate the same `AF_NETLINK` / `NETLINK_ROUTE` / `RTMGRP_IPV4_IFADDR`
  watcher goroutine and `net.Interfaces()` IPv4 matcher.
- **Inconsistent Voice CLI / `corpus.json` handling**:
  `adapters/voice-webrtc-pion/run` already delegates CLI parsing and
  `corpus.json` asset lookup to `adapters/voice_session.py:configure()`, while
  `adapters/voice-websocket-tcp/main.go` manually defines 14 `flag.*Var` flags
  and hardcodes `filepath.Join(o.input, o.uplink+".wav")` instead of resolving
  asset paths from `corpus.json`.

Implementation steps:

1. **Consolidate onto one Go module `adapters/go.mod` and shared `adapters/voicekit/`**:
   - Replace the two separate `adapters/voice-webrtc-pion/go.{mod,sum}` and
     `adapters/voice-websocket-tcp/go.{mod,sum}` files with one
     `adapters/go.mod` + `adapters/go.sum` (`module github.com/moq-dev/bench/adapters`),
     keeping `go build -C adapters/voice-webrtc-pion .` and
     `go build -C adapters/voice-websocket-tcp .` working seamlessly without
     local `replace` directives.
   - Create `adapters/voicekit/` containing:
     - `opus.go`: shared CGo `libopus` 48 kHz / 20 ms VOIP encoder/decoder,
       live settings readback (`Bitrate`, `SampleRate`, `Mode`, `Lookahead`),
       and `Pins(modulePaths, extra)` reading `go`, `libopus`, and pinned
       module dependency versions from `debug.ReadBuildInfo()`.
     - `media.go`: shared `WAVHeader`, `ReadWAV`, `WriteWAV`, `Block`,
       `NowMS`, `MonotonicMS`, `SleepUntil`, `WriteJSON`, and `EmitEvent`.
     - `netlink.go`: shared `WatchAddr(moved chan<- struct{})`,
       `InterfaceOf(ip)`, and `IPv4Of(ifaceName)`.
     - `config.go`: shared `Config` struct deserializing
       `adapters/voice_session.py:configure()` JSON and shared
       `WriteManifestAndMetadata()` helper.

2. **Migrate both Go adapters onto `adapters/voicekit/` and `adapters/voice_session.py`**:
   - Update `adapters/voice-webrtc-pion/` to import `voicekit` for Opus, WAV,
     JSON, monotonic clock/events, Netlink watcher, interface lookup, `Config`,
     and `Pins`.
   - Replace `adapters/voice-websocket-tcp/run` with a thin Python entrypoint
     calling `adapters/voice_session.py:configure()` (matching
     `adapters/voice-webrtc-pion/run`), remove the 14 manual `flag.*Var` flags
     from `adapters/voice-websocket-tcp/main.go`, resolve `uplink` and
     `downlink` WAV paths from `Config` (backed by `corpus.json`), and import
     `voicekit` for Opus, WAV, JSON, clock/events, Netlink watcher, interface
     lookup, and `Pins` — keeping `pcm16` FIR resampling and WebSocket/TCP
     transport logic isolated in `adapters/voice-websocket-tcp/`.

3. **Update build scripts, `quest.toml`, and `test_cache.py`**:
   - Update `quest.toml` path scopes for `voice-webrtc-pion`,
     `voice-webrtc-pion-live`, `voice-websocket-tcp`,
     `voice-websocket-tcp-netem`, and `site` to cover `adapters/go.mod`,
     `adapters/go.sum`, and `adapters/voicekit/**`, plus add a unit test task
     (or run `go test -C adapters ./voicekit`) covering `voicekit`.
   - Update `test_cache.py:entries()` so `go test -C adapters/<pkg>` resolves
     shared module files (`adapters/go.mod`, `adapters/go.sum`, and imported
     `adapters/voicekit/*.go`).
   - Verify `.github/workflows/bench.yml`'s `go build -C adapters/voice-*`
     steps and `site/test/workflow.test.ts` remain green.

4. **Verify**:
   - Add Go unit tests in `adapters/voicekit/` covering WAV round-trip, Opus
     encode/decode + settings readback + version pins, `Config` decoding, and
     `EmitEvent`.
   - Run `go test -C adapters ./...`, `just check`, and `just ci`.

## Hosts

- linux - Linux Netlink address watcher and two-netns Voice tests run on Linux

## Related

- [Enforce complete component version pins across all A/V and Voice adapters](/quest/m0/complete-adapter-version-pinning.md) - shared `voicekit.Pins()` guarantees identical `go` and `libopus` pins on Pion and WebSocket-TCP
- [Verify Voice kernel netem seeds, bidirectional traffic, and atomic cache unpacking](/quest/m0/voice-seed-readback-and-cache-atomicity.md) - updates `adapters/voice-webrtc-pion/build` and `adapters/voice-websocket-tcp/build` for atomic output replacement
