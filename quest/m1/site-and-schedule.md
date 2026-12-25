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

Steps:

- Confirm that Chrome 160 or later is stable on Linux and that the pinned
  Chromium exposes the estimates with no feature flag. If it slipped, wait.
- Run the full matrix, 109 cells × 3 seeds = 327 captures and about 5¾ hours,
  one of them for grading on 8 cores, by dispatching `.github/workflows/bench.yml` with `run` and
  `av`. It publishes only a complete run. This first publication locks epoch 1.
- If a capture is voided for contention, the run ends and can't resume. Fix the
  host, never the check, and start again.
- Watch the first upload, since the publisher has only met a stub of R2. If R2
  answers with an unexpected code, land a fix for `publish/store.py`, since
  re-running the job would use the old commit. The machine that measured still
  has the run, but must never get a token. Copy the run to a trusted machine and
  upload it there, as [publish/README.md](/publish/README.md) shows under By
  hand, with a short-lived R2 token. Then dispatch `deploy`.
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
- [Add p99 latency, post-step recovery metrics, and A/V link-rate series](/quest/m0/p99-recovery-and-link-series.md) - locks `p99`, post-step recovery, and 100 ms link series into epoch 1 before first publication
- [Enforce WebRTC CPU-limitation gates and widen browser drain tail](/quest/m0/cpu-limitation-and-drain-hardening.md) - proves zero software-encode CPU throttling and full deep-queue tail capture before epoch 1 locks
- [Surface per-role CPU and RSS metrics from host.jsonl](/quest/m0/per-role-resource-metrics.md) - publishes server/client CPU and peak RSS in epoch 1
- [Align server uplink ladder demand, CPU-only decode guard, and codec/CC metadata](/quest/m0/bias-server-uplink-and-decode-parity.md) - removes 1-rung vs 3-rung relay uplink bias, blocks hardware decode asymmetry, and records live codec/transport metadata
- [Fix A/V freeze threshold, audio PLC/ViSQOL alignment, lip-sync tails, effective FPS, and 180p barcode](/quest/m0/bias-av-grader-and-barcode.md) - fixes freeze/cadence, NetEq PLC credit, ViSQOL splice clicks, negative lip sync, effective FPS, and 180p barcode readability
- [Tap MoQ JS A/V directly at canvas/AudioWorklet and tighten SpeakerClock](/quest/m0/bias-moq-js-direct-capture.md) - removes MoQ JS double-hop capture overhead and `composited()` stall subtraction
- [Mirror reverse-path impairment, drop uncongested Voice cellular profiles, and count A/V offered bytes](/quest/m0/bias-reverse-netem-and-voice-profiles.md) - mirrors wireless loss/jitter onto ACK/RTCP paths and counts offered vs delivered A/V wire bitrate
- [Plot real per-seed trade-off points, coverage annotations, and partial-outage markers](/quest/m1/bias-honest-tradeoff-charts.md) - replaces synthetic cross-seed medians with real per-seed medoid points, visible coverage labels, and outage markers
- [Add zero-human perceptual audio, artifact, and AECMOS-48k graders](/quest/m0/perceptual-audio-and-aecmos-graders.md) - locks non-gating clicks/buzz, True Peak/LUFS, and DNSMOS P.835 into epoch 1 before first publication

## Related

- [Generate static SVG charts, overlaid timelines, and summary reports in publish](/quest/m1/publish-static-reports.md) - publishes portable charts and `summary.json` for `README.md` and `moq.dev`
- [Add interactive side-by-side comparator, Methodology Cards, and cell repro receipts](/quest/m1/side-by-side-comparator-and-cards.md) - enriches `bench.moq.dev` scenario and cell pages
- [Annotate trends with component versions and emit run-over-run regression diffs](/quest/m1/version-trends-and-regression-diff.md) - adds version markers and CI regression diffs across published runs

## Closes

- [moq-dev/bench#6](https://github.com/moq-dev/bench/issues/6)
