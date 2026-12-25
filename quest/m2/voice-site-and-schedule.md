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
- Reread the notes in `publish/voice.json`, which the site prints beside the
  numbers. Each must still be true for the pinned `moq`, such as the MoQ JS Opus
  setting ([moq-dev/moq#13582](https://github.com/moq-dev/moq/issues/13582)), and the relay
  holding a turn's end ([moq-dev/moq#13385](https://github.com/moq-dev/moq/issues/13385), now closed).
- Run the full `voice-epoch-1` matrix (10 adapters × 29 scenarios, less 5 echo
  cells without a browser and 36 budget cells on the 4 rows with no budget to set, × 3 seeds:
  747 captures, about 4 hours with grading on 8 cores) by dispatching
  `.github/workflows/bench.yml` with `run` and `voice`. It publishes only a
  complete run. This first publication locks `voice-epoch-1`. A rehearsal on 2026-12-24
  recorded all 249 cells at seed 1 and Clean at seeds 2 and 3, and no cell failed. Two
  things remain for this run to prove: the impaired cells at seeds 2 and 3, and packaging
  all three seeds. The packager accepted the recorded cells only with its seed list cut to
  1, or its matrix cut to Clean. Contention voided 30 of the 269 on a shared host, and one void ends a run.
- Verify that it renders on `bench.moq.dev/voice` with working Pareto charts and
  playable conversation clips. Without a published A/V run, the site shows only
  the Voice view, and nothing needs changing for that.
- Turn on the monthly cron in `bench.yml`, set `SUITE` and `run-name` for
  it, since a schedule has no inputs, and allow `schedule` in `site/test/workflow.test.ts`.
- File a follow-up issue in `moq-dev/moq.dev` to link `bench.moq.dev/voice`
  from the Voice AI blog posts and ask the maintainer to try and promote it.

## Waiting

- Maintainer: decide [moq-dev/bench#136](https://github.com/moq-dev/bench/issues/136) before the
  run. The grader counts intact sound as lost when its packet is a fraction of a millisecond
  late, which can end a run on Clean's 98% floor. Changing that changes a formula.
- Maintainer (action): approve the runner that measures, which the
  [A/V launch](/quest/m1/site-and-schedule.md) waits for too. Both suites use
  `bench.yml`, so nothing more needs admitting. Verify that it is online.

## Scheduled

- 2027-01-05 - Chrome 160 is planned to become stable

## Closes

- [moq-dev/bench#10](https://github.com/moq-dev/bench/issues/10)
