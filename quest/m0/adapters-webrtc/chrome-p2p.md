# [M] Chrome WebRTC P2P adapter

## Goal

Implement the Chrome WebRTC P2P adapter (`adapters/webrtc-chrome-p2p/`) driving
two headless Chromium peers (`libwebrtc`, H.264 + Opus, single adaptive
encoder) with SDP host candidates rewritten onto `moq-shaper` over isolated
loopback, capturing black-box rendered video/audio and emitting a runtime
`adapter.json` populated from WebRTC `getStats()`.

## Plan

- The adapter now negotiates one H.264 + Opus stream, signals only the shaper candidate, captures canvas and Web Audio playout, and reports the selected ICE pair and RTP observations. Run the runner in the loopback-only namespace documented in the adapter README.
- Resolve the Clean failure before counting impaired results. On Chromium 156.0.8078.4, libwebrtc reported bandwidth limitation and ended at 480×270. The receiver decoded 296 of 300 frames, but only 244 reached the canvas. Check presentation loss separately from encoder adaptation and investigate Web Audio latency against video playout. Preserve the stock controller, real presentation times and epoch gates.
- Verify Clean and one impaired profile in both directions through the runner with all three seeds.

## Related

- [moq-dev/bench#5](https://github.com/moq-dev/bench/issues/5) - parent WebRTC adapters issue
