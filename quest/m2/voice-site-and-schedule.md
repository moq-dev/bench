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

Decided 2026-12-25 (maintainer, `/quest-plan`):

- ✅ Hold the first Voice publication until Voice `p99`/stale-note cleanup,
  per-role CPU/RSS attribution, and non-gating perceptual/DSP + AECMOS-48k
  grading land (and are exercised by `epoch-1-verify.md`) so `voice-epoch-1`
  locks with them in place (rejected: launch on schema 14 and defer to epoch 2;
  keep non-blocking).
- ✅ Hold the first Voice publication until the dark-matter measurement-bias
  fixes (tightened `SpeakerClock`, bidirectional Voice blackouts with the three
  uncongested `cellular-*` scenarios dropped, null-EoT + `trailing_lost_ms`,
  in-band WebRTC signaling, Voice adapter timing/contract parity, and honest
  per-seed Pareto charts with dropped-ending markers) land before
  `voice-epoch-1` locks; drop epoch-2 matrix expansions (`1.5x–2x` TTS speeds,
  cross-traffic bufferbloat, 5 seeds) from epoch-1 planning (rejected: gate
  launch on matrix expansions too; publish unblocked and defer bias fixes to
  epoch 2).

Decided 2026-12-27 (maintainer, `/quest-plan`):

- ✅ Freeze pre-launch features/metrics/UI until the first public run lands,
  and defer Epoch 2 explorations (1-to-many broadcast vs LL-HLS/WHEP, competing
  cross-traffic) until after first publication (rejected: plan Epoch 2 now;
  drop audit follow-ups).
- ✅ Trim Voice `uplink-blackout` from 9 cells to 4 (`{500, 1500} × {mid, end}`,
  cutting 201 → 151 cells / 603 → 453 captures) before `voice-epoch-1` locks,
  and allow up to 2 logged reruns per full run strictly for `ContendedHost`
  voids (rejected: keep all 9 blackout cells; keep zero retries).

Steps:

- Confirm that Chrome 160 or later is stable on Linux. If it slipped, wait.
- Reread the notes in `publish/voice.json`, which the site prints beside the
  numbers. Each must still be true for the pinned `moq`, such as the MoQ JS Opus
  setting ([moq-dev/moq#13582](https://github.com/moq-dev/moq/issues/13582)).
- Run the full `voice-epoch-1` matrix (151 cells × 3 seeds = 453 captures once
  `trim-epoch-1-matrices.md` lands) by dispatching
  `.github/workflows/bench.yml` with `run` and `voice`. It publishes only a
  complete run. This first publication locks `voice-epoch-1`.
- Verify that it renders on `bench.moq.dev/voice` with working Pareto charts and
  playable conversation clips. Without a published A/V run, the site shows only
  the Voice view, and nothing needs changing for that.
- Turn on the monthly cron in `bench.yml`, set `SUITE` and `run-name` for
  it, since a schedule has no inputs, and allow `schedule` in `site/test/workflow.test.ts`.
- File a follow-up issue in `moq-dev/moq.dev` to link `bench.moq.dev/voice`
  from the Voice AI blog posts and ask the maintainer to try and promote it.

## Scheduled

- 2027-01-05 - Chrome 160 is planned to become stable

## Required

- [Trim Epoch 1 A/V workloads and Voice uplink-blackout grid before lock](/quest/m0/trim-epoch-1-matrices.md) - locks the trimmed 151-cell Voice matrix
- [Allow bounded, logged capture reruns strictly for ContendedHost voids](/quest/m0/bounded-contention-retries.md) - protects the launch run from single contention blips
- [Rehearse the full voice-epoch-1 matrix on the runner](/quest/m2/voice-harness/epoch-1-verify.md) - finds what would end the published run, and proves the packager on a whole matrix

## Related

- [Prune pre-launch schema shims and unused Voice catalog entries](/quest/m3/prune-prelaunch-site-shims.md) - deletes nonexistent-run schema shims and unused barge-in catalog entries before launch
- [Add a fast single-seed MoQ inner-loop benchmark](/quest/m3/fast-moq-inner-loop.md) - non-blocking developer inner loop
