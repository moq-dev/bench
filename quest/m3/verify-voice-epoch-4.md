# [S] Verify and cut over to Voice Epoch 4

## Goal

Complete the remaining pre-cutover verification for the staged Voice Epoch 4
matrix, then cut the active Voice default over from Epoch 3 to Epoch 4 only
after its calibration, rehearsal, browser AEC, and report/site gates are green.
Keep published Voice Epochs 1 and 3 immutable and keep the Epoch 3 adapter
compatibility branches through the cutover commit so rollback remains atomic.

## Plan

- The Epoch 4 rehearsal passed on the x86_64 `nixos` runner (`rehearse voice
  epoch 4`, run 52909635651, commit 0a3b8df8). The three-seed browser AEC
  sweep ran separately on `azure-arm` (aarch64). Calibration verification,
  objective Clean gates, kernel netem and NAT-rebind evidence, blackout
  schedules, latency pairing, and the full staged matrix were green before
  cutover.
- The three-seed browser AEC evidence is recorded in
  [`profiles/voice-epoch-4/calibration.md`](../../profiles/voice-epoch-4/calibration.md).
  It includes ERLE, `uplink.wer`, `aec.double_talk_wer`, entity accuracy,
  AECMOS, and paired speech coverage for all 15 captures. `uplink.wer` is the
  gate column. `aec.double_talk_wer` does not separate every row in every seed.
- The site, report, grader, runner, quick diagnostics, tests, fixtures, and
  documentation now agree on active Epoch 4 with no staged epoch. Published
  Epochs 1 and 3 remain immutable, and Epoch 3 compatibility branches remain
  until the post-merge default rehearsal is green.
- After the Jan 2 08:00 UTC Voice cron finishes publishing, the maintainer
  merges this PR. On that same `main` commit, dispatch the default Voice and
  A/V `rehearse` jobs. Revert this whole cutover commit if either fails. Once
  both are green, fast-forward `release/bench` to that commit before the next
  cron, then remove the Epoch 3 compatibility branches in a follow-up.

## Waiting

- Maintainer (action): Hold this PR without merging or queueing it until the
  Jan 2 08:00 UTC Voice cron has finished publishing. Then merge it, dispatch
  the default Voice and A/V rehearsals on that same `main` commit, and revert
  the whole cutover if either fails. After both pass, fast-forward
  `release/bench` before the next cron, then remove the Epoch 3 compatibility
  branches in a follow-up.

## Hosts

- linux - full Voice Epoch 4 two-netns netem rehearsal runs on Linux
- nix - required pre-cutover Voice Epoch 4 rehearsal

## Closes

- [moq-dev/bench#250](https://github.com/moq-dev/bench/issues/250) - unified AEC room and calibration, to close only after the three-seed evidence passes

## Related

- [moq-dev/bench#248](https://github.com/moq-dev/bench/issues/248) - `nat-rebind` fairness
- [moq-dev/bench#249](https://github.com/moq-dev/bench/issues/249) - per-seed blackout phase offsets
- [moq-dev/bench#251](https://github.com/moq-dev/bench/issues/251) - pilot vs. `buzz_ms`
- [moq-dev/bench#252](https://github.com/moq-dev/bench/issues/252) - month abbreviations
- [moq-dev/bench#269](https://github.com/moq-dev/bench/issues/269) - reply dropout added-delay metric and start/mid placements
- [moq-dev/bench#302](https://github.com/moq-dev/bench/issues/302) - exact 2 ms wait rounding in `grader/audio.py:unbroken()`
- [moq-dev/bench#312](https://github.com/moq-dev/bench/issues/312) - raise Voice Epoch 4 `recovery_timeout_ms` to 8000 ms for Chrome headroom
- [moq-dev/bench#332](https://github.com/moq-dev/bench/issues/332) - cross-architecture Voice Epoch 4 pilot and ViSQOL calibration
