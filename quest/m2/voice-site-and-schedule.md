# [S] Publish the first Voice run on bench.moq.dev/voice

## Goal

Publish one complete, validated `voice-epoch-1` run on `bench.moq.dev/voice`,
turn on its monthly schedule, and file the `moq-dev/moq.dev` follow-up issue to
link and promote it. It may launch before the A/V views.

## Plan

Decided 2026-12-24 (maintainer, `/quest-yolo`):

- ✅ "you can launch whenever": once the results are ready and complete, launch
  without asking again.
- ✅ "Use 161, publish later": every browser row runs stock Chromium 161, even
  while Chrome's stable release is older, and nothing is published until
  Chrome 160 is the stable release (planned for 2027-01-05).

Steps:

- Confirm that Chrome 160 or later is stable on Linux. If it slipped, wait.
- Run the full `voice-epoch-1` matrix through the Voice workflow. Publish only a
  complete run. This first publication locks `voice-epoch-1`.
- Verify that it renders on `bench.moq.dev/voice` with working Pareto charts and
  playable side-by-side conversation clips, then turn on the monthly cron.
- If the A/V views have not launched, show only the Voice view, with no empty
  tabs.
- File a follow-up issue in `moq-dev/moq.dev` to link `bench.moq.dev/voice`
  from the Voice AI blog posts and ask the maintainer to try and promote it.

## Waiting

- Maintainer (action): approve the runner that measures, which the
  [A/V launch](/quest/m1/site-and-schedule.md) waits for too. Verify that it is
  online and also admits the Voice workflow on `main`.

## Scheduled

- 2027-01-05 - Chrome 160 is planned to become stable

## Required

- [Build the bench.moq.dev/voice view and Voice run workflow](/quest/m2/voice-site.md) - the view and workflow this launches
- [Verify all 0.22.x voice-epoch-1 contenders end-to-end](/quest/m2/voice-harness/epoch-1-verify.md) - verified `0.22.x` `voice-epoch-1` bundle (launches without waiting on `0.23` barge-in or `0.24` Wasm AEC)

## Closes

- [moq-dev/bench#10](https://github.com/moq-dev/bench/issues/10)
