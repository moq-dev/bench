# [S] Gate Voice corpus calibration in quest.toml gate tier

## Goal

Promote `grader/voice-calibrate --verify` from `nightly` into the path-scoped
`gate` tier in `quest.toml` and verify both the active Voice epoch and any
staged Voice epoch so cross-architecture ViSQOL or alignment regressions on
`x86_64-linux` (like `#332` introduced by PR `#279`) fail `just ci` before
merge while staying cached for PRs that do not touch Voice grading or policies.

## Plan

Decided 2026-12-30 (maintainer, `/quest-plan` from 2026-12-31 24h PR audit):

- ✅ Gate `grader/voice-calibrate --verify` in `quest.toml`'s `gate` tier for
  both active and staged Voice epochs while keeping `#337`'s pilot calibration
  approach, rather than keeping calibration `nightly`-only or reworking ViSQOL
  scoring (pilot cancellation already failed empirically in
  `grader/voice/score.py` because codec-reshaped pilot residue makes 16 kbps
  Opus outscore time-stretched 32 kbps VOIP).

Implementation steps:

- **Support active + staged verification in `grader/voice/calibrate.py` /
  `grader/voice-calibrate`**:
  - Either add a `--all-epochs` (or `--active-and-staged`) mode or invoke
    `grader/voice-calibrate --verify` once for `ACTIVE` and (when `STAGED` is
    set in `profiles/voice/epochs.toml`) once with `--epoch <STAGED>` without
    hardcoding epoch numbers in `quest.toml` (so Voice Epoch 4 cutover and
    future Voice Epoch 5 staging require zero `quest.toml` edits).
  - Keep calibration output paths distinct per epoch (e.g.
    `.tmp/voice-calibrate/verify-epoch-<n>.json`) so running both epochs in one
    command does not clobber the first report.
- **Promote `voice-corpus-live` in `quest.toml`**:
  - Change `[tests.voice-corpus-live]` in `quest.toml` from `tier = "nightly"`
    to `tier = "gate"` (keep `paths` tightly scoped to `grader/voice-calibrate`,
    `grader/voice/**`, `grader/__init__.py`, `grader/audio.py`,
    `grader/perceptual.py`, `grader/stamp.py`, `grader/report.py`,
    `grader/y4m.py`, `profiles/voice/**`, `profiles/voice-epoch-*/**`, and
    `flake.lock` so `libopus`/`visqol` pin bumps also invalidate the cache,
    while unrelated runner/adapter/site PRs hit the cache cleanly).
  - Confirm `test_cache.py` passes with the updated paths and command, and
    verify both active (Epoch 3) and staged (Epoch 4, fixed by PR `#337`)
    pass `grader/voice-calibrate --verify` on `x86_64-linux`.
- **Tests & validation**:
  - Add a unit test in `grader/test_voice.py` covering the multi-epoch
    invocation helper (active-only vs. active + staged selection).
  - Run `just check` and `just ci` on `x86_64-linux` (verifying
    `voice-corpus-live` executes cleanly for both active and staged epochs).

## Hosts

- x86_64 - verifies floating-point `libopus` + ViSQOL separation matching the `nixos` benchmark host
- linux - full `just ci` gate verification runs on Linux

## Related

- [Verify and cut over to Voice Epoch 4](/quest/m3/verify-voice-epoch-4.md) - Voice Epoch 4 cutover gated on `#332` calibration
- [moq-dev/bench#332](https://github.com/moq-dev/bench/issues/332) - x86_64-linux Voice Epoch 4 ViSQOL calibration failure that motivated gating calibration
