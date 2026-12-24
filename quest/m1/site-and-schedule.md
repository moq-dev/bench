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
  stay quiet for all 516 (rejected: recording a disturbed capture again).
- ✅ Publish from GitHub-hosted runners and measure on our own machine, which
  never holds a token (rejected: a wiped runner of our own for publishing).

Steps:

- Confirm that Chrome 160 or later is stable on Linux and that the pinned
  Chromium exposes the estimates with no feature flag. If it slipped, wait.
- Run the full `(9 adapters × dual 1:1 scenarios × 3 seeds)` matrix, 516
  captures, by dispatching `.github/workflows/bench.yml` with `run`. It
  publishes only a complete run. This first publication locks epoch 1.
- If a capture is voided for contention, the run ends and can't resume. Fix the
  host, never the check, and start again.
- Watch the first upload, since conditional writes and the bucket lock have only
  met a stub. If R2 answers with an unexpected code, land a fix for
  `publish/store.py`, since re-running the job would use the old commit. The run
  is still on the machine that measured it, so upload it from there as
  [publish/README.md](/publish/README.md) shows under By hand, with a
  short-lived R2 token, and dispatch `deploy`.
- Verify the run on `bench.moq.dev` with working side-by-side video playback,
  then turn on the monthly cron, which `bench.yml` marks, and allow `schedule`
  in `site/test/workflow.test.ts`.
- File a follow-up issue in `moq-dev/moq.dev` to link `bench.moq.dev` from
  `moq.dev` and ask the maintainer to try and promote it.

## Waiting

- Maintainer (action): create the bucket, Worker, tokens, `publish` environment
  and key pair that [publish/README.md](/publish/README.md) lists under One-time
  setup. Verify by dispatching `bench.yml` with `deploy`: before the first run
  its `upload` job must reach "nothing is published yet".
- Maintainer (action): approve the runner that measures. It doesn't exist yet:
  its host is `nixos` if the check in
  [moq-dev/bench#94](https://github.com/moq-dev/bench/issues/94) finds it quiet
  enough, and a cloud VM created for each run if not. Verify that the runner is
  online, admits only `bench.yml` on `main`, and has the label that `measure`
  names in `bench.yml`.

## Scheduled

- 2027-01-05 - Chrome 160 is planned to become stable

## Required

- [Verify all 4 v1 MoQ adapters end-to-end](/quest/m0/adapters-moq/README.md) - all 4 MoQ rows validated through `runner/`
- [Verify all 5 v1 WebRTC adapters end-to-end](/quest/m0/adapters-webrtc/README.md) - all 5 WebRTC rows validated through `runner/`

## Closes

- [moq-dev/bench#6](https://github.com/moq-dev/bench/issues/6)
