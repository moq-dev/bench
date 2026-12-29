# [S] Verify Epoch 2 HLS, QMux WebSocket, and JS bundle-size reports

## Goal

Rehearse and verify the integrated Epoch 2 playback arms (`moq-js-ws`,
`hls-ll`, `hls-classic`) alongside existing Epoch 1 A/V rows on
`profiles/epoch-2/` (`clean`, `av-bloat`, `cellular-step`) and the static
consumer JS bundle-size comparison end-to-end on Linux, cut the active A/V
default over from Epoch 1 to Epoch 2 (`active = 2` in `profiles/av/epochs.toml`)
only once all arms pass `AGENTS.md` anti-tamper invariants and Epoch 1/2 site
compatibility, and close
[moq-dev/bench#228](https://github.com/moq-dev/bench/issues/228).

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

- Run a pre-cutover live Linux `tc netem` rehearsal across the full staged
  Epoch 2 matrix via the non-default Epoch 2 selector (both the three new
  playback arms `moq-js-ws`, `hls-ll`, `hls-classic` on `clean`, `av-bloat`,
  and `cellular-step`, and the seven existing A/V rows against any updated
  `profiles/epoch-2/` windows) and confirm:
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
- **Cut the active A/V default over to Epoch 2** only after the full Linux
  rehearsal above is green:
  - Flip `active = 2` (and final Epoch 2 `schema_version`) in
    `profiles/av/epochs.toml` so `grader/report.py`, `runner/matrix.py`, and
    `publish/run.py` all cut over to `profiles/epoch-2/` (`runs/2/...`) from
    one source of truth, keeping `profiles/epoch-1/` immutable and
    `site/src/lib/data.ts` reading both Epoch 1 (`1: [14]`) and Epoch 2 runs
    (`AGENTS.md` Rule 6).
  - After the cutover merges to `main` (well clear of the monthly `0 8 1 * *`
    cron window), immediately dispatch `.github/workflows/bench.yml`
    (`rehearse` on `av`) to verify a complete Epoch 2 bundle on the benchmark
    host, reverting the `active = 2` flip before the next cron if `rehearse`
    fails.
- Update top-level docs (`README.md`, `runner/README.md`, `publish/README.md`)
  for the Epoch 2 playback arms, Epoch 2 cutover, and bundle-size report where
  needed.
- Run `just check` and `just ci`.

## Required

- [Add MoQ JS QMux WebSocket playback arm](/quest/m4/moq-js-qmux-websocket-arm.md) - QMux WebSocket arm must land before end-to-end verification
- [Add LL-HLS and classic HLS playback arms](/quest/m4/hls-and-ll-hls-arms.md) - LL-HLS and classic HLS arms must land before end-to-end verification
- [Add static consumer JS bundle-size comparison](/quest/m4/js-bundle-size-comparison.md) - bundle-size comparison must land before end-to-end verification

## Hosts

- linux - end-to-end two-netns netem matrix rehearsal runs on Linux

## Closes

- [moq-dev/bench#228](https://github.com/moq-dev/bench/issues/228)
