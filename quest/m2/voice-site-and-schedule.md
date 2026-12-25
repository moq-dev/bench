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

Steps:

- Confirm that Chrome 160 or later is stable on Linux. If it slipped, wait.
- Reread the notes in `publish/voice.json`, which the site prints beside the
  numbers. Each must still be true for the pinned `moq`, such as the MoQ JS Opus
  setting ([moq-dev/moq#13582](https://github.com/moq-dev/moq/issues/13582)).
- Run the full `voice-epoch-1` matrix (10 adapters × 29 scenarios, less 5 echo
  cells without a browser and 36 budget cells on the 4 rows with no budget to set, × 3 seeds:
  747 captures, about 4 hours with grading on 8 cores) by dispatching
  `.github/workflows/bench.yml` with `run` and `voice`. It publishes only a
  complete run. This first publication locks `voice-epoch-1`.
- Verify that it renders on `bench.moq.dev/voice` with working Pareto charts and
  playable conversation clips. Without a published A/V run, the site shows only
  the Voice view, and nothing needs changing for that.
- Turn on the monthly cron in `bench.yml`, set `SUITE` and `run-name` for
  it, since a schedule has no inputs, and allow `schedule` in `site/test/workflow.test.ts`.
- File a follow-up issue in `moq-dev/moq.dev` to link `bench.moq.dev/voice`
  from the Voice AI blog posts and ask the maintainer to try and promote it.

## Waiting

- Maintainer (action): approve the runner that measures, which the
  [A/V launch](/quest/m1/site-and-schedule.md) waits for too. Both suites use
  `bench.yml`, so nothing more needs admitting. Verify that it is online.

## Scheduled

- 2027-01-05 - Chrome 160 is planned to become stable

## Required

- [Record a complete three-seed `voice-epoch-1` matrix on the runner](/quest/m2/voice-harness/epoch-1-verify.md) - finds what would end the published run, and proves the packager on a whole matrix
- [Add p99 latency, post-step recovery metrics, and A/V link-rate series](/quest/m0/p99-recovery-and-link-series.md) - locks Voice `downlink.latency_ms.p99` and cleans up the stale `moq#13385` note before `voice-epoch-1` locks
- [Surface per-role CPU and RSS metrics from host.jsonl](/quest/m0/per-role-resource-metrics.md) - publishes Voice server/client CPU and peak RSS in `voice-epoch-1`
- [Align server uplink ladder demand, CPU-only decode guard, and runtime codec metadata](/quest/m0/bias-server-uplink-and-decode-parity.md) - locks Voice `opus_mode` runtime contract and packager metadata before `voice-epoch-1` locks
- [Tap MoQ JS A/V directly at canvas/AudioWorklet and tighten SpeakerClock](/quest/m0/bias-moq-js-direct-capture.md) - tightens `SpeakerClock` discontinuity threshold to `20 ms` before `voice-epoch-1` locks
- [Mirror reverse-path impairment, drop uncongested Voice cellular profiles, and count A/V offered bytes](/quest/m0/bias-reverse-netem-and-voice-profiles.md) - locks bidirectional Voice blackouts and the 26-scenario matrix before first publication
- [Fix Voice null-EoT on dropped endings, in-band WebRTC signaling, and adapter timing/contract parity](/quest/m0/bias-voice-timing-signaling-and-eot.md) - locks null-EoT/`trailing_lost_ms`, in-band WebRTC signaling, and timing/contract parity before first publication
- [Plot real per-seed trade-off points, coverage annotations, and partial-outage markers](/quest/m1/bias-honest-tradeoff-charts.md) - renders real per-seed medoid Pareto points and explicit dropped-ending markers on `bench.moq.dev/voice`
- [Add zero-human perceptual audio, artifact, and AECMOS-48k graders](/quest/m0/perceptual-audio-and-aecmos-graders.md) - locks non-gating clicks/buzz, True Peak/LUFS, DNSMOS P.835, and AECMOS-48k into `voice-epoch-1` before first publication
