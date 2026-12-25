# [L] Unify browser adapters on Playwright+Node, one pipe echo room, and one webrtc-stats module

## Goal

Standardize all 7 browser adapters on a single shared Playwright+Node host
driver, one shared PulseAudio pipe echo room, and one shared WebRTC
`getStats()`/SDP observation module under `adapters/chromium/`, eliminating
three duplicated browser-plumbing layers without changing any media behavior or
anti-bypass checks.

## Plan

Decided 2026-12-24 (maintainer, `/quest-plan`):

- ✅ Standardize all 7 browser adapters (`webrtc-chrome-p2p`,
  `webrtc-mediasoup-sfu`, `webrtc-livekit-sfu`, `moq-js-relay`,
  `moq-js-direct`, `voice-webrtc-chrome`, `voice-webrtc-livekit`, plus
  `voice-moq-js`) on ONE shared Playwright+Node driver + ONE shared pipe echo
  room + ONE shared `webrtc-stats.mjs`, superseding
  [moq-dev/bench#66](https://github.com/moq-dev/bench/issues/66) (rejected:
  keep both raw-Chromium Python and Playwright+Node launchers; drop #4). MoQ JS
  rows already require Playwright CDP (`Network.webTransportCreated` /
  `Network.webSocketCreated`) to enforce zero WebSocket fallback, so
  Playwright+Node is the only paradigm that covers all 7 browser adapters.
- ✅ Keep `adapters/chromium/{media,worker,audio}.mjs` and `y4m.py` intact
  (shared, well-tested black-box media boundary), and keep `voice-moq-js/page.js`'s
  in-page WebAudio echo loop until `0.24` Sonora AEC3 lands.

Implementation steps:

- Create a shared `adapters/chromium/driver.mjs` (Playwright launch flags from
  one place, loopback static/media/frame-pipe HTTP server, atomic control-dir
  signaling, tightest-RTT `CLOCK_MONOTONIC` offset calibration, `/proc/net/udp`
  local-hop inspection, and optional CDP WebTransport/WebSocket enforcement) and
  migrate the 3 raw-Chromium Python launchers (`webrtc-chrome-p2p/run`,
  `webrtc-mediasoup-sfu/run`, `voice-webrtc-chrome/run`) and 4 bespoke
  Playwright scripts (`moq-js-relay/driver.mjs`, `webrtc-livekit-sfu/driver.js`,
  `voice-moq-js/caller.mjs`, `voice-webrtc-livekit/session.mjs`) onto it.
- Move `adapters/voice-webrtc-livekit/device.py`'s simpler PulseAudio pipe-device
  echo room into `adapters/chromium/room.py` with one shared `echo_gain()` /
  `impulse()` helper, deleting `adapters/voice-webrtc-chrome/room.py` (218 LoC
  `ctypes` `libpulse-simple`) and duplicate `echo_gain()` copies in
  `adapters/voice_session.py` and `adapters/voice-moq-js/evidence.py`.
- Consolidate the 5 separate WebRTC `getStats()` / SDP parsers
  (`webrtc-chrome-p2p/stats.mjs`, `webrtc-livekit-sfu/stats.js`,
  `webrtc-mediasoup-sfu/stats.js`, `voice-webrtc-chrome/{stats,sdp}.mjs`,
  `voice-webrtc-livekit/stats.mjs`) and their unit tests into one shared
  `adapters/chromium/webrtc-stats.mjs` + `webrtc-stats.test.mjs` (aligning
  payload `encoded_bytes` accounting across WebRTC rows).
- Update `quest.toml` test entries and run `just check` and `just ci`.

## Hosts

- linux - browser and two-netns live adapter tests run on Linux

## Closes

- [moq-dev/bench#66](https://github.com/moq-dev/bench/issues/66)

## Related

- [moq-dev/bench#123](https://github.com/moq-dev/bench/issues/123) - unified `webrtc-stats.mjs` makes `encoded_bytes` consistent across browser WebRTC rows
