# [S] Voice Epoch 4: fix timing pilot collision and month abbreviations

## Goal

Eliminate pilot self-contamination of `buzz_ms` and ViSQOL in Voice grading
(`#251`) and normalize month abbreviations (`#252`) in staged Voice Epoch 4
(`profiles/voice-epoch-4/`), keeping active Voice Epoch 3 untouched until
cutover.

## Plan

Decided 2026-12-28 (maintainer, `/quest-plan`):

- ✅ Keep Voice Epoch 3 (`#247`, already merged in PR `#257`) intact and batch
  `#248`–`#252` into one cohesive staged **Voice Epoch 4** reset rather than
  burning separate epochs per issue (rejected: ship separate epochs per issue).
- ✅ Switch the Voice Epoch 4 stamped timing pilot to an incommensurate chip
  length coprime to 128 samples AND pass unstamped reference + pilot-cancelled
  capture into ViSQOL, gated by an Opus round-trip regression test proving
  `buzz_ms == 0` (rejected: keep the 8-sample / 6 kHz pilot unchanged; remove
  `buzz_ms` from Voice).

Implementation steps:

- **Stage `profiles/voice-epoch-4/policy.toml` if not yet created by a sibling
  Epoch 4 quest**:
  - If `profiles/voice-epoch-4/policy.toml` and `staged = 4` (`[epochs.4]`,
    `schema_version = 21`) in `profiles/voice/epochs.toml` are not yet on
    `main`, copy `profiles/voice-epoch-3/policy.toml` with `epoch = 4` and
    register `staged = 4` (leaving `active = 3` and `profiles/voice-epoch-3/`
    unchanged until [Verify and cut over to Voice Epoch 4](/quest/m3/verify-voice-epoch-4.md)),
    so all five Voice Epoch 4 quests can land concurrently in any order.
- **Fix pilot vs. `buzz_ms` and ViSQOL (`#251`)**:
  - In `grader/audio.py` and `grader/stamp.py`, select a Voice Epoch 4 pilot
    chip length coprime to 128 samples (e.g., 7 or 9 samples at 48 kHz,
    configured via the epoch's corpus/policy metadata so retained A/V Epoch 1
    and Voice Epochs 1–3 keep their 8-sample pilot untouched).
  - In `grader/voice/score.py:score_downlink`, pass **both** unstamped
    reference (`_unstamp(reference, corpus)`) and pilot-cancelled capture
    (`clean`) into `audio.visqol()` so ViSQOL compares clean speech to clean
    speech rather than scoring missing pilot energy as degradation (`_meters()`
    already hands pilot-cancelled `clean` to `perceptual.score()`).
  - Add a deterministic regression test across all 8 pinned corpus speech clips
    passed through an **Opus encode/decode round trip** (where codec-blurred
    residue of the old 8-sample pilot triggers ~1,877 ms of false `buzz_ms`,
    while the new coprime chip length scores `buzz_ms == 0` and `clicks == 0`)
    and verify 10 ms alignment accuracy is preserved.
- **Expand month abbreviations in transcript normalization (`#252`)**:
  - Update `grader/voice/normalize.py` to expand month abbreviations (`jan`
    through `dec`, with optional period, before a day number) to full month
    names (`january`–`december`) and bump `TEXT_NORMALIZER_VERSION` for Voice
    Epoch 4 while retaining prior version validation for Epochs 1–3.
  - Add unit tests in `grader/test_voice.py` covering `"Aug 14"` / `"Aug. 14"`
    matching `"August 14"` without false-positive expansions on non-date words
    (e.g., `"may"` as a modal verb, `"mar"`).
- **Validation**:
  - Run `grader/voice-calibrate --epoch 4` on the staged Voice Epoch 4 pilot
    and normalizer to verify alignment, ViSQOL clean floor, entity accuracy,
    and zero false buzz.
  - Run `just check` and `just ci`.

## Required

- [Replace scattered Voice metric and epoch definitions with a single declarative registry](/quest/m3/voice-metric-registry.md) - provides the staged Voice Epoch 4 registry, `--epoch` selector, and `voice-calibrate --epoch`

## Hosts

- linux - Voice corpus calibration, Opus/ViSQOL, and grader tests run on Linux

## Closes

- [moq-dev/bench#251](https://github.com/moq-dev/bench/issues/251)
- [moq-dev/bench#252](https://github.com/moq-dev/bench/issues/252)

## Related

- [Verify and cut over to Voice Epoch 4](/quest/m3/verify-voice-epoch-4.md) - rehearses and cuts over all staged Voice Epoch 4 changes together
