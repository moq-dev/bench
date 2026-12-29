# [S] Voice Epoch 4: fix timing pilot collision and month abbreviations

## Goal

Eliminate pilot self-contamination of `buzz_ms` and ViSQOL in Voice grading
(`#251`) and normalize month abbreviations (`#252`) in staged Voice Epoch 4
(`profiles/voice-epoch-4/`), keeping active Voice Epoch 3 untouched until
cutover.

## Plan

Decided 2026-12-28 (maintainer, `/quest-plan`):

- ✅ Let draft PR `#257` (`#247`) land as Voice Epoch 3 and batch `#248`–`#252`
  into one cohesive staged **Voice Epoch 4** reset rather than burning separate
  epochs per issue (rejected: pause PR `#257` to fold into Epoch 3; ship
  separate epochs per issue).
- ✅ Switch the Voice Epoch 4 stamped timing pilot to an incommensurate chip
  length coprime to 128 samples AND cancel the pilot before all perceptual and
  ViSQOL meters, gated by a unit test proving undamaged stamped speech scores
  `buzz_ms == 0` (rejected: cancel the existing 8-sample / 6 kHz pilot without
  changing the waveform; remove `buzz_ms` from Voice).

Implementation steps:

- **Stage `profiles/voice-epoch-4/policy.toml`** (registered as `staged` in
  `profiles/voice/epochs.toml` while keeping the active Voice epoch unchanged
  until [Verify and cut over to Voice Epoch 4](/quest/m3/verify-voice-epoch-4.md)).
- **Fix pilot vs. `buzz_ms` and ViSQOL (`#251`)**:
  - In `grader/audio.py` and `grader/stamp.py`, select a Voice Epoch 4 pilot
    chip length coprime to 128 samples (e.g., 7 or 9 samples at 48 kHz,
    configured via the epoch's corpus/policy metadata so retained A/V Epoch 1
    and Voice Epochs 1–3 keep their 8-sample pilot untouched).
  - Cancel the known pilot before running `perceptual.score()` (including
    `buzz_ms` and `clicks`) and pass pilot-cancelled `clean` audio (not raw
    `capture`) into `audio.visqol()` in `grader/voice/score.py:score_downlink`
    so ViSQOL and `buzz_ms` measure transport/codec fidelity rather than pilot
    preservation.
  - Add a deterministic regression test across all 8 pinned corpus speech clips
    asserting that stamped, undamaged speech scores `buzz_ms == 0` and
    `clicks == 0` while preserving 10 ms alignment accuracy in
    `grader/voice-calibrate`.
- **Expand month abbreviations in transcript normalization (`#252`)**:
  - Update `grader/voice/normalize.py` to expand month abbreviations (`jan`
    through `dec`, with optional period, before a day number) to full month
    names (`january`–`december`) and bump `TEXT_NORMALIZER_VERSION` for Voice
    Epoch 4 while retaining prior version validation for Epochs 1–3.
  - Add unit tests in `grader/test_voice.py` covering `"Aug 14"` / `"Aug. 14"`
    matching `"August 14"` without false-positive expansions on non-date words
    (e.g., `"may"` as a modal verb, `"mar"`).
- **Validation**:
  - Run `grader/voice-calibrate` on the staged Voice Epoch 4 pilot and
    normalizer to verify alignment, entity accuracy, and zero false buzz.
  - Run `just check` and `just ci`.

## Required

- [Replace scattered Voice metric and epoch definitions with a single declarative registry](/quest/m3/voice-metric-registry.md) - provides the staged Voice Epoch 4 registry and `--epoch` selector

## Hosts

- linux - Voice corpus calibration, ViSQOL, and grader tests run on Linux

## Closes

- [moq-dev/bench#251](https://github.com/moq-dev/bench/issues/251)
- [moq-dev/bench#252](https://github.com/moq-dev/bench/issues/252)

## Related

- [Verify and cut over to Voice Epoch 4](/quest/m3/verify-voice-epoch-4.md) - rehearses and cuts over all staged Voice Epoch 4 changes together
