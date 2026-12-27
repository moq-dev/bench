# [S] Verify Epoch 2 HLS, QMux WebSocket, and JS bundle-size reports

## Goal

Rehearse and verify the integrated Epoch 2 playback arms (`moq-js-ws`,
`hls-ll`, `hls-classic`) alongside existing Epoch 1 A/V rows on
`profiles/epoch-2/` (`clean`, `av-bloat`, `cellular-step`) and the static
consumer JS bundle-size comparison end-to-end on Linux, confirming all
`AGENTS.md` anti-tamper invariants and Epoch 1/2 site compatibility before
closing [moq-dev/bench#228](https://github.com/moq-dev/bench/issues/228).

## Plan

Decided 2026-12-27 (maintainer, `/quest-import` for
[moq-dev/bench#228](https://github.com/moq-dev/bench/issues/228)):

- ✅ Give `#228` a single dedicated verification quest owning `## Closes` after
  all four implementation quests (`epoch-2-tcp-playback-plumbing`,
  `moq-js-qmux-websocket-arm`, `hls-and-ll-hls-arms`, and
  `js-bundle-size-comparison`) land so `#228` closes only once every arm and
  the bundle-size comparison are integrated and verified together (rejected:
  attach `## Closes` to one sibling quest and risk premature issue closure).

Implementation steps:

- Run a live Linux `tc netem` rehearsal across the Epoch 2 playback arms
  (`moq-js-ws`, `hls-ll`, `hls-classic`) on `clean`, `av-bloat`, and
  `cellular-step` (receiver mode) and confirm:
  - Every Clean seed passes objective capture integrity gates (native 1280×720,
    frame/audio coverage, silence floor, non-corrupt VMAF/ViSQOL) without any
    row-specific gate exemptions (`AGENTS.md` Rule 4).
  - Every seed's `impairment.report.json` proves bidirectional veth traffic,
    kernel seed readback, in-place profile steps, and `>= 50%` byte floor
    against server egress (`AGENTS.md` Rule 2).
  - Every seed's `adapter.json` contains runtime-observed `transport`,
    `video_codec: "h264"`, `audio_codec: "opus"`, TCP `hop` (`10.231.0.1` →
    `10.231.0.2`), 3-rung `ladder`, and pinned component versions (`AGENTS.md`
    Rule 3).
  - Any upstream `moq-dev/moq` gaps (e.g. `hlsjs-ll-final-segment-freeze` or
    QMux WebSocket behavior) are documented cleanly or filed upstream rather
    than patched around in `bench` (`AGENTS.md` Rule 8).
- Generate the static consumer JS bundle-size report (`bundle-sizes.json`) and
  build the site against both retained Epoch 1 synthetic/published data and
  Epoch 2 rehearsal data, verifying neutral rendering (`AGENTS.md` Rule 7),
  coverage-paired conditional metrics (`AGENTS.md` Rule 6), and playable
  side-by-side MP4 evidence for all three new arms.
- Update top-level docs (`README.md`, `runner/README.md`, `publish/README.md`)
  for the Epoch 2 playback arms and bundle-size report where needed.
- Run `just check` and `just ci`.

## Required

- [Add MoQ JS QMux WebSocket playback arm](/quest/m4/moq-js-qmux-websocket-arm.md) - QMux WebSocket arm must land before end-to-end verification
- [Add LL-HLS and classic HLS playback arms](/quest/m4/hls-and-ll-hls-arms.md) - LL-HLS and classic HLS arms must land before end-to-end verification
- [Add static consumer JS bundle-size comparison](/quest/m4/js-bundle-size-comparison.md) - bundle-size comparison must land before end-to-end verification

## Hosts

- linux - end-to-end two-netns netem matrix rehearsal runs on Linux

## Closes

- [moq-dev/bench#228](https://github.com/moq-dev/bench/issues/228)
