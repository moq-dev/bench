# [M] Harden A/V adapters, shared Chromium/WAV framing, and Rule 3/8 integrity lints

## Goal

Fix process/thread teardown leaks and binary-frame stdout fragility across the
shared Chromium and A/V adapters, unify unvalidated 44-byte WAV parsing across
JS/TS adapters, tighten `webrtc-stats.mjs` Rule 3 `applied_min_ms` reporting,
and close verified blind spots in `adapters/test_integrity_lint.py` and
`adapters/test_shipping_chromium.py` plus missing unit tests for shared adapter
helpers.

## Plan

Decided 2026-12-31 (orchestrator, `/quest-plan` from repo-wide read-only bug
hunt):

- ✅ Move `adapters/chromium/browser.py` / `driver.mjs` binary Y4M frame
  streaming off `process.stdout` onto a dedicated pipe fd (`pass_fds` / fd 3)
  and fail closed on short reads or stray sender-mode bytes rather than
  silently truncating frames (rejected: keeping raw binary frames multiplexed
  with stdout where any dependency `console.log` corrupts the stream).
- ✅ Close the `test_integrity_lint.py` blind spots mechanically and track the
  existing live `adapters/voice-moq-native/src/relay.rs` `--log-level info`
  tracing scraper in `adapters/integrity_allowlist.json` tied to
  `/quest/m8/retire-voice-moq-native-crate.md` rather than leaving it
  undetected (rejected: leaving `--log-level` Rust log scraping and
  `globalThis.<WebAPI>` monkey-patching unscanned).
- ✅ Leave `moq-native/adapter.py` and `moq-js-relay/page.js` bounded auto
  delay wiring to `/quest/m4/av-epoch-2-latency-budget-sweeps.md` (PR `#335`),
  fixing only the remaining Rule 3 partial-application masking in
  `adapters/chromium/webrtc-stats.mjs` (and fixed-delay readback in
  `moq-js-relay/page.js` only if still echoed after PR `#335`).

Implementation steps:

- **Adapter teardown & thread cleanup**:
  - In `adapters/webrtc-mediasoup-sfu/driver.mjs:8-14`, manage `sfu.mjs` (and
    its `mediasoup-worker` child) with an `AsyncDisposableStack` / `try-finally`
    kill hook (matching `adapters/chromium/livekit.mjs:51-56`) and propagate
    post-`drive()` SFU non-zero exits instead of swallowing them on
    `failure.promise.catch(() => {})`.
  - In `adapters/moq-js-relay/run:39-61`, join/tear down the browser `Thread`
    in a `finally` block before unwinding `ExitStack` and `TemporaryDirectory`
    when `relay.websocket_sessions()` raises, and fix the misleading
    `"receiver browser exited before sent"` message for the `mode == "receiver"`
    publisher role.
- **Shared Chromium binary framing, IPC, and WAV header validation**:
  - In `adapters/chromium/browser.py:57-68` and
    `adapters/chromium/driver.mjs:284-290`, pass a dedicated pipe fd (`pass_fds`)
    for length-prefixed I420 frames instead of multiplexing onto `stdout`, and
    fail loud on truncated frame headers/payloads or unexpected bytes in sender
    mode.
  - Add one shared RIFF/48 kHz/mono/PCM16 WAV header parser in
    `adapters/chromium/` and replace the four hardcoded 44-byte/unguarded
    `indexOf("data")` parsers in `adapters/chromium/media.mjs:349`,
    `adapters/voice-webrtc-chrome/session.mjs:10`,
    `adapters/voice-webrtc-livekit/session.mjs:128`, and
    `adapters/voice-moq-js/synthesizer.ts:18-21`.
  - Include `os.getpid()` in `adapters/control.py:8-13` temp filenames (matching
    `adapters/control.mjs:9`).
- **Rule 3 `applied_min_ms` strictness**:
  - In `adapters/chromium/webrtc-stats.mjs:170-180`, require every active media
    receiver to report a finite `jitterBufferTarget` before reporting a non-null
    `applied_min_ms` (and fail closed if audio/video receivers disagree) rather
    than taking `Math.max(...floors)` over whichever subset happened to apply.
  - After PR `#335`, verify `adapters/moq-js-relay/page.js` reads fixed-delay
    `applied_min_ms`/`applied_max_ms` from live `player.sync` state rather than
    echoing the input `fixed` constant.
- **Close Rule 3/8 integrity-lint and shipping-Chromium blind spots**:
  - Replace the five existing hardcoded `transport`/codec literals with live
    runtime-observed values (from negotiated WebRTC stats/SDP/socket/codec
    objects rather than string constants) so expanding `FIELDS` passes with
    zero orphan allowlist entries:
    - `adapters/chromium/webrtc-stats.mjs:117`
    - `adapters/voice-webrtc-chrome/manifest.py:44`
    - `adapters/voice-webrtc-livekit/page.mjs:106`
    - `adapters/voice-webrtc-pion/main.go:182`
    - `adapters/voice-websocket-tcp/session.go:156`
  - In `adapters/test_integrity_lint.py`:
    - Detect Rust/non-Python `moq-relay` / `moq` log scraping (`--log-level`
      paired with tracing output parsing) and Python variable-indirection reads
      of `*.path.read_text()`, adding an explicit allowlist entry for
      `adapters/voice-moq-native/src/relay.rs` pointing to
      `quest/m8/retire-voice-moq-native-crate.md`.
    - Detect `globalThis.<WebAPI> = ...` / `window.<WebAPI> = ...` constructor
      monkey-patching on media/transport APIs (`VideoEncoder`, `VideoDecoder`,
      `AudioEncoder`, `AudioDecoder`, `WebTransport`,
      `MediaStreamTrackProcessor`, `MediaStreamTrackGenerator`) so
      `adapters/chromium/webrtc-stats.mjs:6`'s LiveKit `RTCPeerConnection`
      stats-observer subclass stays cleanly permitted without an orphan
      allowlist entry (or replace `webrtc-stats.mjs:6` with a public LiveKit
      hook if available before extending the rule to `RTCPeerConnection`).
      Also detect unallowlisted `._pc` reach-ins. Do not add a blanket
      exemption. Replace `adapters/webrtc-mediasoup-sfu/peer.js:101-102` via
      public mediasoup `transport.getStats()`/`produce` SDP info if available.
      Any remaining read-only SDP inspection must have an explicit entry in
      `adapters/integrity_allowlist.json` with its owning quest and a narrow
      path/symbol, and the lint must fail closed for every other `._pc` use.
    - Expand `FIELDS` beyond the 4 backend keys to cover hardcoded `transport`,
      `video_codec`, `audio_codec`, `negotiated_codec`, `applied_min_ms`,
      `applied_max_ms`, and `audio_decoder`, and catch simple local-variable
      string-constant shorthand (`const decoder = "opus"; return { decoder }`).
  - In `adapters/test_shipping_chromium.py:9`, also ban
    `--force-fieldtrial-params`, `--enable-blink-test-features`, and
    `--disable-features`.
- **Unit tests for shared adapter helpers**:
  - Add unit tests for `adapters/chromium/browser.py` (dedicated frame pipe,
    truncated frame rejection, WAV validation), `adapters/control.py` and
    `adapters/control.mjs` (`controlServer`/`controlPost`/`unixProxy`),
    `adapters/moq_relay.py` (`Relay.websocket_sessions`),
    `adapters/voice_session.py` (`parse_call`/`configure`),
    `adapters/chromium/webrtc-stats.mjs` (`liveKitPeers`, `redMedia`,
    `latencyBudget` partial-application rejection), and
    `adapters/webrtc-mediasoup-sfu/sfu.mjs` RTP deduplication.
- Run `just check` and `just ci`.

## Required

- [Verify and cut over to Voice Epoch 4](/quest/m3/verify-voice-epoch-4.md) - respects the active Voice Epoch 4 cutover freeze before editing Voice adapters' WAV parsing and manifest reporting

## Hosts

- linux - live mediasoup, `moq-js-relay`, and Chromium adapter tests run on Linux

## Related

- [Wire MoQ bounded auto delay and add A/V Epoch 2 latency-budget sweeps](/quest/m4/av-epoch-2-latency-budget-sweeps.md) - touches `moq-js-relay/page.js` and `moq-native/adapter.py` latency-budget reporting
- [Retire MoQ RUST_LOG regex scrapers onto structured CLI and relay telemetry](/quest/m8/retire-moq-rust-log-scraping.md) - companion Rule 8 log-scraping retirement
- [Retire adapters/voice-moq-native into stock moq CLI and drop Cargo from flake.nix](/quest/m8/retire-voice-moq-native-crate.md) - retires the `voice-moq-native/src/relay.rs` allowlist entry
