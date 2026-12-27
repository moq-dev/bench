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
  stay quiet for all 327 (rejected: recording a disturbed capture again).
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

Steps:

- Confirm that Chrome 160 or later is stable on Linux and that the pinned
  Chromium exposes the estimates with no feature flag. If it slipped, wait.
- Dispatch `bench.yml` with `rehearse` and `av`, which nothing can publish. A rehearsal of
  seed 1 on 2026-12-24 found no fault of ours, but nothing has recorded the impaired cells
  at seeds 2 and 3, graded a whole run in batches, or sealed one. Its scores must not lead
  to a change in a gate, profile, formula or matrix.
- Run the full matrix (92 cells × 3 seeds = 276 captures once
  `trim-epoch-1-matrices.md` lands, about 4¾ hours including grading on 8
  cores) by dispatching `.github/workflows/bench.yml` with `run` and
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

## Scheduled

- 2027-01-05 - Chrome 160 is planned to become stable

## Required

- [Trim Epoch 1 A/V workloads and Voice uplink-blackout grid before lock](/quest/m0/trim-epoch-1-matrices.md) - locks the trimmed 92-cell A/V matrix
- [Allow bounded, logged capture reruns strictly for ContendedHost voids](/quest/m0/bounded-contention-retries.md) - protects the multi-hour launch run from single contention blips

## Closes

- [moq-dev/bench#6](https://github.com/moq-dev/bench/issues/6)

## Related

- [Prune pre-launch schema shims and unused Voice catalog entries](/quest/m3/prune-prelaunch-site-shims.md) - deletes nonexistent-run schema shims before launch
- [Add a fast single-seed MoQ inner-loop benchmark](/quest/m3/fast-moq-inner-loop.md) - non-blocking developer inner loop
