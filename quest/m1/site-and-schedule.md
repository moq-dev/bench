# [S] Publish the first A/V run and launch bench.moq.dev

## Goal

Publish one complete, validated A/V run on `bench.moq.dev`, turn on the monthly
schedule, and file the `moq.dev` link and maintainer promotion issue.

## Plan

Decided 2026-12-24 (maintainer, `/quest-yolo`):

- ✅ "you can launch whenever": once the results are ready and complete, launch
  without asking again.
- ✅ "Use 161, publish later": every browser row runs stock Chromium 161, even
  while Chrome's stable release is older, and nothing is published until
  Chrome 160 is the stable release (planned for 2027-01-05), because the MoQ JS
  rows need its default `WebTransport.getStats()` send-rate estimates.
- ✅ No retries: one disturbed capture ends a run, so the host that measures must
  stay quiet for all 276 (rejected: recording a disturbed capture again).
- ✅ "wtf trim it down, use nixos, and set nice levels if you have to": the A/V
  matrix keeps only tests that no other repeats, and runs are measured on `nixos`
  with priority over other work there (rejected: cloud VMs created for each run).
- ✅ Publish from GitHub-hosted runners and measure on our own machine, which
  never holds a token (rejected: a wiped runner of our own for publishing).
- ✅ The first run doesn't wait for open MoQ fixes. It publishes whatever `moq`
  version is pinned once the rest is ready, so results are never held back until
  MoQ looks better (rejected: waiting for
  [moq-dev/moq#13628](https://github.com/moq-dev/moq/issues/13628), or for every
  MoQ issue this benchmark filed).

Decided 2026-12-25 (maintainer, `/quest-plan`):

- ✅ Hold the first A/V publication until the four `m0` epoch-1 hardening
  quests (`p99`/recovery/link series, WebRTC CPU-limitation gate & drain tail,
  per-role CPU/RSS, and non-gating perceptual/DSP audio grading) land so
  epoch 1 locks with those metrics and gates in place (rejected: launch on
  schema 9 and defer to epoch 2; keep non-blocking).
- ✅ Hold the first A/V publication until the dark-matter measurement-bias fixes
  (server uplink ladder parity & CPU-only decode guard, A/V grader & 180p
  barcode fixes, direct MoQ JS A/V capture, reverse-path netem & offered wire
  bitrate, and honest per-seed trade-off plots) land before epoch 1 locks;
  drop heavy epoch-2 matrix expansions (5 seeds, 30 s stationary windows,
  burst-loss/reordering/fixed-byte-buffer profiles, native 30 fps clip
  replacement, HLS target) from epoch-1 planning (rejected: gate epoch-1 launch
  on matrix expansions too; publish unblocked and defer bias fixes to epoch 2).

Decided 2026-12-27 (maintainer, `/quest-plan`):

- ✅ Freeze pre-launch features/metrics/UI until the first public run lands,
  and defer Epoch 2 explorations (1-to-many broadcast vs LL-HLS/WHEP, competing
  cross-traffic) until after first publication (rejected: plan Epoch 2 now;
  drop audit follow-ups).
- ✅ Drop A/V `workloads/` (`game-stream`, `screen-share`) before Epoch 1 locks
  (cutting 109 → 92 cells / 327 → 276 captures) and allow up to 2 logged reruns
  per full run strictly for `ContendedHost` voids, superseding the 2026-12-24
  zero-retries rule (rejected: keep `workloads/`; keep zero retries).

Decided 2026-12-27 (maintainer, /quest-run):

- ✅ Drop the `2027-01-05` Chrome 160 stable hold, superseding the `2026-12-24`
  `"Use 161, publish later"` date gate: run the full 3-seed A/V rehearsal now
  and publish both A/V and Voice live runs on pinned Chromium 161 without
  waiting for Chrome 160 to hit stable (rejected: hold A/V publication until
  `2027-01-05`; hold both live publications until `2027-01-05`).

Decided 2026-12-29 (maintainer, `/quest-plan` 24-hour PR audit):

- ✅ Freeze all remaining A/V-path `m3` refactors and bug fixes behind this
  launch quest now that PR `#274` (upload tarball security + `host.verify_log()`)
  and PR `#287` (narrow test cache scopes + tiered live suites) have landed on
  `main`: run a fresh `rehearse av` (replacing `52375284643`, which passed on
  `c5336ed` before subsequent `m3` merges touched A/V code) and immediately
  dispatch `run av` to publish A/V Epoch 1 and unblock `quest/m4/` (rejected:
  hold A/V launch further for `#272`/`#276`/other `m3` work; skip PR `#274`).

Steps:

- Confirm that the pinned Chromium 161 exposes `WebTransport.getStats()`
  send-rate estimates with no feature flag.
- Dispatch `bench.yml` with `rehearse` and `av`, which nothing can publish.
  (Run `52375284643` passed on `c5336ed`, but subsequent `m3` PRs `#261`,
  `#266`, `#273`, `#274`, `#275`, and `#287` modified A/V code, so run one
  fresh `rehearse av` on current `main` before launching.) Its scores must not
  lead to a change in a gate, profile, formula or matrix.
- Once `rehearse av` is green (if
  [Publish scheduled runs from a fast-forwarded release/bench ref](/quest/m3/decouple-cron-release-ref.md)
  has landed), confirm every cron-enabled suite (`voice` as well as `av`) has a
  green default `rehearse` on that exact `main` commit per the shared-ref
  promotion rule, then fast-forward `release/bench` to that commit before
  dispatching `run av`.
- Run the full matrix (92 cells × 3 seeds = 276 captures, about 4¾ hours including
  grading on 8 cores) by dispatching `.github/workflows/bench.yml` with `run` and
  `av`. It publishes only a complete run. This first publication locks epoch 1.
- Up to 2 `ContendedHost` voids may retry automatically and are recorded in
  `run.json`; a 3rd contention void or any adapter/grade failure still ends the
  run without resuming. Fix the host, never the check, and start again.
- Watch the first upload, since the publisher has only met a stub of R2. If R2
  answers with an unexpected code, land a fix for `publish/store.py`, then
  dispatch `publish` with the ID of the sealed `run` artifact from the measuring workflow, as
  [publish/README.md](/publish/README.md#when-publishing-fails) shows.
- Verify the run on `bench.moq.dev` with working side-by-side video playback,
  then turn on the monthly cron, which `bench.yml` marks, and allow `schedule`
  in `site/test/workflow.test.ts`.
- File a follow-up issue in `moq-dev/moq.dev` to link `bench.moq.dev` from
  `moq.dev` and ask the maintainer to try and promote it.

## Closes

- [moq-dev/bench#6](https://github.com/moq-dev/bench/issues/6)
