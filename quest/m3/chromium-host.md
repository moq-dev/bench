# [S] Share one Chromium host module across Chrome P2P and mediasoup

## Goal

Chrome P2P and mediasoup share one host module in `adapters/chromium/`, so a
capture or shutdown fix lands once, with no change in behavior. Keep
`webrtc-livekit-sfu` and `moq-js-*` out of scope; they drive Chromium
differently.

## Plan

Extract the shared Python host code from `adapters/webrtc-chrome-p2p/run` and
`adapters/webrtc-mediasoup-sfu/run` into a module under `adapters/chromium/`
(beside `y4m.py` and `browser.py`), covering `publish`, `wait`, `read_pcm`, the
loopback HTTP handler (`media.mjs`, `worker.mjs`, `audio.mjs`, `config`,
`clock`, `pcm`, `video`, `frame`, `done`, `error`), CLI argument parsing and
role/mode media-path checks, Chromium discovery/launch/teardown wiring, and
WAV/Y4M capture output (`y4m.finish` and frame-size/timestamp verification).

Preserve the per-adapter differences in each `run` script:

- **Page scripts & SFU process:** mediasoup checks `MEDIASOUP_WORKER_BIN`,
  serves its esbuild bundle as `peer.js`, and starts/supervises/reports/kills
  `sfu.mjs` on the `peer` role; Chrome P2P serves `peer.js` and `stats.mjs`
  directly from disk.
- **Control-name pattern:** preserve mediasoup's wider `control/([a-z-]+)`
  pattern (needed for hyphenated control files like `finished-impaired` and
  `report-reply`).
- **ICE route check:** Chrome P2P checks `remote == peer_ip`; mediasoup checks
  `remote == peer_ip` for `impaired` and `remote == "127.0.0.1"` for `peer`.
- **Capture & shutdown order:** mediasoup must publish `received.json` before
  writing the capture so the sender reads simulcast rung sizes before Chromium
  forgets them, then syncs on `finished-{role}.json` before querying the SFU
  report and writing `manifest_out`; Chrome P2P writes capture and
  `manifest_out` before `observed.json`/`received.json`.

Verification: `adapters/test_build.py` captures `webrtc-mediasoup-sfu` live,
but not `webrtc-chrome-p2p` (which has no `build` script). Verify with a
before-and-after live capture on both `webrtc-chrome-p2p` and
`webrtc-mediasoup-sfu` (comparing `adapter.json`, `timestamps.json`, and
captured media/shutdown behavior), plus `just ci`.

## Closes

- [moq-dev/bench#66](https://github.com/moq-dev/bench/issues/66)
