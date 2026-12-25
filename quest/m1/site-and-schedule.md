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
  stay quiet for all 372 (rejected: recording a disturbed capture again).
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
- ✅ If [moq-dev/moq#13684](https://github.com/moq-dev/moq/issues/13684) isn't in our
  `moq` pin by 2027-01-05, launch without `moq-js-direct`. The site names the row as
  left out because it failed the lip sync gate, with a link to the bug, and a later run
  adds it (rejected: waiting for the fix, or loosening the gate).

Steps:

- Confirm that Chrome 160 or later is stable on Linux and that the pinned
  Chromium exposes the estimates with no feature flag. If it slipped, wait.
- Dispatch `rehearse` with `av` first. A rehearsal of seed 1 on 2026-12-24 found no fault of
  ours, but nothing has recorded the impaired cells at seeds 2 and 3, graded a whole run in
  batches, or sealed one. Its scores must not lead to a change in a gate, profile, formula or matrix.
- Run the full matrix, 124 cells × 3 seeds = 372 captures and about 6½ hours,
  one of them for grading on 8 cores, by dispatching `.github/workflows/bench.yml` with `run` and
  `av`. It publishes only a complete run. This first publication locks epoch 1.
- If a capture is voided for contention, the run ends and can't resume. Fix the
  host, never the check, and start again.
- Watch the first upload, since the publisher has only met a stub of R2. If R2
  answers with an unexpected code, land a fix for `publish/store.py`, then
  dispatch `publish` with the ID of the workflow run that measured, as
  [publish/README.md](/publish/README.md) shows.
- Verify the run on `bench.moq.dev` with working side-by-side video playback,
  then turn on the monthly cron, which `bench.yml` marks, and allow `schedule`
  in `site/test/workflow.test.ts`.
- File a follow-up issue in `moq-dev/moq.dev` to link `bench.moq.dev` from
  `moq.dev` and ask the maintainer to try and promote it.

## Waiting

- Maintainer (action): approve the runner that measures. It doesn't exist yet:
  register it on `nixos`, with the priority over other work there that
  [moq-dev/bench#94](https://github.com/moq-dev/bench/issues/94) settles. Verify
  that the runner is online, admits only `bench.yml` on `main`, and has the label
  that `measure` names in `bench.yml`.

## Scheduled

- 2027-01-05 - Chrome 160 is planned to become stable

## Required

- [Verify all 4 v1 MoQ adapters end-to-end](/quest/m0/adapters-moq/README.md) - all 4 MoQ rows validated through `runner/`

## Closes

- [moq-dev/bench#6](https://github.com/moq-dev/bench/issues/6)
