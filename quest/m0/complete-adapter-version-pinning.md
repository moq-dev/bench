# [S] Enforce complete component version pins across all A/V and Voice adapters

## Goal

Ensure every A/V and Voice adapter reports runtime-observed versions or full
commit SHAs for every client SDK, server binary, and codec/runtime component it
actually runs, resolve `moq-relay` strictly from `$BENCH_MOQ_NATIVE`, and
validate per-row required component pins (including `MOQ_REV`) in Voice just as
strictly as in A/V.

## Plan

Verified version-pinning gaps on `main`:

- **Missing `livekit-client` SDK version in both suites**:
  `adapters/webrtc-livekit-sfu/client.nix` copies `livekit-client/package.json`
  into `$BENCH_LIVEKIT_CLIENT`, and `LivekitClient.version` is exposed at
  runtime, yet neither `adapters/webrtc-livekit-sfu/driver.mjs` nor
  `adapters/voice-webrtc-livekit/session.mjs` reports `livekit-client` in
  `versions` (only `livekit` server version is reported). Meanwhile
  `webrtc-mediasoup-sfu` reports `mediasoup-client` alongside `mediasoup`, but
  `runner/matrix.py` `ROWS["webrtc-mediasoup-sfu"].components` does not even
  require `mediasoup-client`.
- **Voice `moq-relay` runs from ambient `$PATH` and reports bare semver instead
  of the pinned git SHA**:
  `adapters/voice-moq-js/run` and `adapters/voice-moq-native/src/relay.rs`
  spawn bare `"moq-relay"` from `$PATH` and report `moq-relay --version`
  (semver) instead of spawning `$BENCH_MOQ_NATIVE/bin/moq-relay` and reporting
  the 40-char commit SHA from `$BENCH_MOQ_NATIVE/revision` (unlike A/V
  `moq-native-relay` and `moq-js-relay`).
- **Voice `runner/voice/contract.py:verify_adapter()` does not enforce per-row
  required components or `MOQ_REV`**: it only checks that `versions` is a
  non-empty dict whose values match `_PIN`. Any Voice row could drop a required
  component or run an unpinned `moq` / `moq-relay` commit without failing
  verification.
- **Voice Pion omits `go` and `libopus` pins**:
  `adapters/voice-webrtc-pion/main.go` reports only `{"pion": version}`,
  whereas `adapters/voice-websocket-tcp/session.go` reports `go`,
  `coder-websocket`, and `libopus`.

Implementation steps:

1. **Report complete runtime versions in every adapter**:
   - `adapters/webrtc-livekit-sfu/room.js` / `driver.mjs` and
     `adapters/voice-webrtc-livekit/page.mjs` / `session.mjs`: read
     `LivekitClient.version` from the loaded SDK at runtime and include
     `"livekit-client"` in `versions`.
   - `adapters/voice-moq-js/run` and `adapters/voice-moq-native/src/relay.rs`:
     execute `$BENCH_MOQ_NATIVE/bin/moq-relay` explicitly (failing loud if
     `BENCH_MOQ_NATIVE` is unset) and report the 40-char git SHA from
     `$BENCH_MOQ_NATIVE/revision` as `versions["moq-relay"]`, matching A/V
     `moq-native-relay` and `moq-js-relay`.
   - `adapters/voice-webrtc-pion/main.go`: add `go` (`runtime.Version()` without
     `"go"` prefix) and `libopus` (parsed from `opusVersion()`, matching
     `adapters/voice-websocket-tcp/codec.go`) to `versions`.

2. **Enforce required per-row components and `MOQ_REV` in both runners**:
   - In `runner/matrix.py`, add `"livekit-client"` to
     `ROWS["webrtc-livekit-sfu"].components` and `"mediasoup-client"` to
     `ROWS["webrtc-mediasoup-sfu"].components`.
   - In `runner/voice/matrix.py`, add `components: tuple[str, ...]` to every
     `VoiceRow` (listing exact required caller and agent pins, e.g.
     `caller.chromium`, `agent.livekit`, `caller.livekit-client`,
     `agent.livekit-client`, `caller.moq`, `agent.moq`, `agent.moq-relay`,
     `caller.pion`, `caller.go`, `caller.libopus`, `caller.coder-websocket`,
     etc.).
   - In `runner/voice/contract.py:verify_adapter()`, verify every required
     component for `expected` is present, matches `_PIN`, and that every
     `moq` / `moq-relay` component pin equals `MOQ_REV` from `flake.lock`
     (matching `runner/transport.py:verify()`).

3. **Update synthetic fixtures and tests**:
   - Update `publish/synthetic.py` and `publish/synthetic_voice.py` so
     synthetic runs emit the complete component pin sets.
   - Update unit and live tests across `runner/test_runner.py`,
     `runner/test_voice.py`, `adapters/voice-moq-js/`,
     `adapters/voice-moq-native/`, `adapters/voice-webrtc-livekit/`,
     `adapters/voice-webrtc-pion/`, `publish/test_publish.py`, and `site/test/`
     (including negative tests verifying missing `livekit-client` or wrong
     Voice `moq-relay` SHA fails verification).
   - Run `just check` and `just ci`.

## Waiting

- Maintainer: should complete component version pinning (`livekit-client`, `mediasoup-client`, Voice `moq-relay` SHA, Pion `go`/`libopus`) gate the first public A/V and Voice launches (2027-01-05) or land non-blockingly under `## Related`?
  - Keep under `## Related` and land before publication without adding a launch gate (Recommended) - avoids blocking the 2027-01-05 schedule while closing all version-pinning gaps as soon as this `[S]` quest merges.
  - Gate `site-and-schedule.md` and `voice-site-and-schedule.md` under `## Required` - guarantees the very first archived immutable runs include `livekit-client` and the Voice `moq-relay` commit SHA.

## Hosts

- linux - Voice and A/V adapter and contract verification tests run on Linux

## Related

- [Fix external Linux host isolation, batch CPU detection, and local moq overrides](/quest/m0/external-linux-isolation-and-moq-override.md) - coordinates diagnostic local-`moq` pin handling with `MOQ_REV` verification
- [Publish full host, toolchain, corpus provenance and chart statistics](/quest/m1/peer-review-provenance-and-chart-credibility.md) - surfaces complete adapter and toolchain pins in reports and charts
- [Unify PhaseSupervisor, moq-relay launcher, and A/V scenario definitions](/quest/m3/unify-phase-supervisor-and-av-profiles.md) - shares `moq-relay` startup in `adapters/moq_relay.py`
- [Publish the first A/V run and launch bench.moq.dev](/quest/m1/site-and-schedule.md) - improves published A/V component completeness (`livekit-client`, `mediasoup-client`)
- [Publish the first Voice run on bench.moq.dev/voice](/quest/m2/voice-site-and-schedule.md) - improves published Voice component completeness (`livekit-client`, `moq-relay` SHA, Pion `go`/`libopus`)
