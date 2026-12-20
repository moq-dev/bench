# [L] Chrome WebRTC P2P adapter

## Goal

Implement the Chrome WebRTC P2P adapter (`adapters/webrtc-chrome-p2p/`) driving
two headless Chromium peers (`libwebrtc`, H.264 + Opus, single adaptive
encoder) with SDP host candidates rewritten onto `moq-shaper` over isolated
loopback, capturing black-box rendered video/audio and emitting a runtime
`adapter.json` populated from WebRTC `getStats()`.

## Plan

- Use the shared Chromium workers for stamped track injection and processor capture. Keep both peers in the documented loopback-only namespace, using the stock controller, negotiated H.264 and Opus, and the shaper as the sole signaled route.
- Resolve the Clean failure before counting impaired results. All three seeds on Chromium 156.0.8078.4 captured every decoded frame (296/300) with no shaper losses. The encoder still rose only from 320×180 to 480×270. Audio coverage and sync also missed the epoch gates.
- Verify Clean and low-bw in both impaired directions through the runner with all three seeds.

## Waiting

- Maintainer: How should we investigate stock Chromium startup and playout after the Clean traces showed bandwidth limitation even on direct loopback?
  - Trace libwebrtc adaptation and audio playout on the pinned build (Recommended) - isolate the encoder and audio clock behavior without changing controller settings or scoring
  - Compare another Chromium build in a separate diagnostic - test for a version-specific regression before changing the pin

## Related

- [moq-dev/bench#5](https://github.com/moq-dev/bench/issues/5) - parent WebRTC adapters issue
