# [S] Verify Epoch 2 HLS, QMux WebSocket, latency budgets, and TCP bufferbloat

## Goal

Rehearse and verify the complete integrated A/V Epoch 2 matrix — playback arms
(`moq-js-ws`, `hls-ll`, `hls-classic`), 3-tier `av-bloat` latency-budget sweeps
(`interactive`, `game-stream`, `live-2s`) with MoQ bounded auto delay and
frontier plots, the `tcp-bloat` competing-TCP bufferbloat scenario, the seven
existing A/V rows on `profiles/epoch-2/`, and the static consumer JS
bundle-size comparison — end-to-end on Linux, cut the active A/V default over
from Epoch 1 to Epoch 2 (`active = 2` in `profiles/av/epochs.toml`) once all
arms and scenarios pass `AGENTS.md` anti-tamper invariants and Epoch 1/2 site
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

Decided 2026-12-29 (maintainer, `/quest-plan`):

- ✅ Bundle A/V `av-bloat` latency-budget sweeps (via `moq#13803`) and A/V
  `tcp-bloat` competing-TCP bufferbloat into this same unified Epoch 2 cutover
  so WebRTC, MoQ bounded budgets, QMux WS, LL-HLS, and HLS launch together on
  one frontier and pay only one full `nixos` rehearsal (rejected: cut Epoch 2
  for `#228` alone and defer latency budgets + competing-TCP bloat to A/V
  Epoch 3).

Implementation steps:

- Confirm cross-quest integration before starting the full rehearsal:
  - `moq-js-ws` has `can_decoupled=True` in `runner/matrix.py` (participating
    in the `av-bloat` latency-budget sweeps alongside the 4 v1 MoQ rows).
  - All three `playback-relay` rows (`moq-js-ws`, `hls-ll`, `hls-classic`) run
    `clean`, `av-bloat`, `cellular-step`, and `tcp-bloat` in receiver mode.
- Run a pre-cutover live Linux `tc netem` rehearsal across the full staged
  Epoch 2 matrix via the non-default Epoch 2 selector (`--epoch 2`) covering
  all 10 rows (7 v1 + `moq-js-ws`, `hls-ll`, `hls-classic`), the 3 `av-bloat`
  latency-budget sweeps (`interactive`, `game-stream`, `live-2s`), and
  `tcp-bloat`, and confirm:
  - Every Clean seed passes objective capture integrity gates on Epoch 2's
    *Tears of Steel* source clip (`clip = "tears-of-steel"`, at the final
    staged Epoch 2 `schema_version`, native 1280×720, frame/audio coverage,
    silence floor, non-corrupt VMAF/ViSQOL) without any row-specific gate
    exemptions (`AGENTS.md` Rule 4), and `run.json` records
    `clip: "tears-of-steel"` with Blender Foundation *Tears of Steel*
    attribution rendered by `site/src/lib/clip.ts`.
  - Every seed's `impairment.report.json` proves bidirectional veth traffic,
    kernel seed readback, in-place profile steps (or competing-TCP
    `delivered_bytes > 0` / `peak_backlog_bytes >= 0.8 * queue_bytes` on
    `tcp-bloat`), and
    `>= 50%` media-only byte floor against server/sender egress (`AGENTS.md`
    Rule 2).
  - Every seed's `adapter.json` contains runtime-observed `transport`,
    `video_codec: "h264"`, `audio_codec: "opus"`, verified `hop` / `ice_pair`
    (`10.231.0.1` → `10.231.0.2`), 3-rung `ladder` / `simulcast`, pinned
    component versions, and exact runtime-applied `latency_budget` on swept
    cells (`AGENTS.md` Rule 3).
  - Any upstream `moq-dev/moq` gaps (e.g. `hlsjs-ll-final-segment-freeze` or
    QMux WebSocket behavior) are documented cleanly or filed upstream rather
    than patched around in `bench` (`AGENTS.md` Rule 8).
- Generate the static consumer JS bundle-size report (`bundle-sizes.json`) and
  build the site against both retained Epoch 1 synthetic/published data and
  Epoch 2 rehearsal data, verifying neutral rendering (`AGENTS.md` Rule 7),
  coverage-paired conditional metrics (`AGENTS.md` Rule 6), the unified
  `av-bloat` latency-budget frontier plot, `tcp-bloat` link facts & recovery
  metrics, and playable side-by-side MP4 evidence for all new arms and
  scenarios.
- **Cut the active A/V default over to Epoch 2** only after the full Linux
  rehearsal above is green:
  - Flip `active = 2` (and final Epoch 2 `schema_version`) in
    `profiles/av/epochs.toml` so `grader/report.py`, `runner/matrix.py`, and
    `publish/run.py` all cut over to `profiles/epoch-2/` (`runs/2/...`) from
    one source of truth, keeping `profiles/epoch-1/` immutable and
    `site/src/lib/data.ts` reading both Epoch 1 (`1: [14]`) and Epoch 2 runs
    (`AGENTS.md` Rule 6).
  - After the cutover merges to `main` (well clear of the weekly `0 8 * * 5`
    cron window), immediately dispatch `.github/workflows/bench.yml`
    (`rehearse` on `av`) to verify a complete Epoch 2 bundle on the benchmark
    host, reverting the `active = 2` flip before the next cron if `rehearse`
    fails. Once `rehearse` is green (following [Promoting a
    release](/publish/README.md#promoting-a-release)), confirm every
    cron-enabled suite (`av` and `voice`) has a green default `rehearse` on
    that exact `main` commit per the shared-ref promotion rule before
    fast-forwarding `release/bench` so the next scheduled A/V cron publishes
    Epoch 2 without releasing unrehearsed Voice code.
- Update top-level docs (`README.md`, `runner/README.md`, `publish/README.md`)
  for the Epoch 2 playback arms, latency-budget sweeps, `tcp-bloat`, Epoch 2
  cutover, and bundle-size report where needed.
- Run `just check` and `just ci`.

## Required

- [Add LL-HLS and classic HLS playback arms](/quest/m4/hls-and-ll-hls-arms.md) - LL-HLS and classic HLS arms must land before end-to-end verification
- [Render A/V latency-budget frontiers on bench.moq.dev](/quest/m4/av-latency-frontier-site.md) - latency-budget sweeps and frontier site views must land before unified Epoch 2 cutover
- [Fix cross-traffic accounting, sink lifecycle, and FlowObserver TCP scaling](/quest/m4/fix-cross-traffic-accounting-and-flow-observer.md) - `tcp-bloat` accounting, sink teardown, and `hls-tcp` `FlowObserver` fixes must land before Epoch 2 rehearsal
- [Add missing grader randomized oracles and gate A/V Epoch 2 alignment fix](/quest/m4/add-grader-oracles-and-staged-alignment-fixes.md) - A/V Epoch 2+ `_spliced()` clock-stall gate must land before Epoch 2 becomes immutable
- [Add per-phase dynamic metrics for stepped A/V scenarios in Epoch 2](/quest/m4/av-epoch-2-phase-metrics-and-recovery.md) - Epoch 2 per-phase dynamic metrics must land before Epoch 2 becomes immutable
- [Harden capture, resume, and publish verification parity and anti-tamper evidence binding](/quest/m3/harden-runner-publish-verification-parity.md) - binds `tcp-bloat` schedules, media-only counters, and backlog to raw kernel evidence before rehearsal
- [Verify and cut over to Voice Epoch 4](/quest/m3/verify-voice-epoch-4.md) - freezes runner, grader, and publisher inputs until the rehearsed Epoch 4 cutover completes

## Hosts

- linux - end-to-end two-netns netem matrix rehearsal runs on Linux

## Closes

- [moq-dev/bench#228](https://github.com/moq-dev/bench/issues/228)
