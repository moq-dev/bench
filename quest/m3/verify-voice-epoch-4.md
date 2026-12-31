# [S] Verify and cut over to Voice Epoch 4

## Goal

Complete the remaining pre-cutover verification for the staged Voice Epoch 4
matrix, then cut the active Voice default over from Epoch 3 to Epoch 4 only
after its calibration, rehearsal, browser AEC, and report/site gates are green.
Keep published Voice Epochs 1 and 3 immutable and keep the Epoch 3 adapter
compatibility branches through the cutover commit so rollback remains atomic.

## Plan

- Rehearse the full staged Voice Epoch 4 matrix with `--epoch 4` on Linux and
  `nixos`. [moq-dev/bench#332](https://github.com/moq-dev/bench/issues/332)
  calibrated its pilot on x86_64-linux and aarch64-linux
  (`pilot_chip_samples = 11`, `pilot_seed = 3`, `min_visqol_mos = 4.4`), and
  `grader/voice-calibrate --verify --epoch 4` passes. Verify objective Clean
  capture gates, `buzz_ms == 0`, 16 kbps Opus and telephone-band rejection,
  kernel netem and NAT-rebind evidence, blackout offsets and durations,
  `downlink.added_delay_ms` coverage pairing, and all 32 profiles / 207 cells.
- Finish the three-seed browser AEC sweep through the unified room. Verify
  `echoCancellation: false` for MoQ JS, paired WER/entity/ERLE/AECMOS results,
  and that every working canceller beats the uncancelled baseline by at least
  10 dB ERLE, stays below 60% WER, and beats the uncancelled baseline WER in
  every seed. Keep #250 open until this evidence is complete.
- Verify retained Voice Epochs 1 and 3 together with staged Epoch 4 through
  the site and report compatibility build. Check every page, chart, player,
  timeline, `llms.txt`, and `publish report` output, including older receipts
  without embedded table metadata or `downlink.added_delay_ms`.
- In the cutover commit, rename active-epoch profile and chart names to the
  `tts-blackout-{500,1500}-{start,mid}` and `-max-{100,5000}` forms in
  `runner/quick.py`, the Voice adapter live tests, `runner/test_voice*.py`,
  `publish/test_publish.py`, `site/test/voice.test.ts`, `runner/fixtures/tc.json`,
  and the README, runner, voice, grader, and publish documentation. Flip
  `active = 4` in `profiles/voice/epochs.toml` only after the pre-cutover
  rehearsal is green. Keep the Epoch 3 compatibility branches until the
  post-merge default rehearsal is green, then remove them in a follow-up.
- After merge, stay clear of the monthly `0 8 2 * *` cron and dispatch the
  default Voice `rehearse`. Revert the whole cutover commit immediately if it
  fails. Confirm every cron-enabled suite has a green default rehearsal on the
  exact same `main` commit before fast-forwarding `release/bench`, following
  [Promoting a release](/publish/README.md#promoting-a-release).
- Run `just check` and `just ci`.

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
