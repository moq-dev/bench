# [S] Fix exact 2 ms wait rounding in grader/audio.py:unbroken() for new epochs

## Goal

Fix the float-rounding mismatch in `grader/audio.py:unbroken()` ([moq-dev/bench#302](https://github.com/moq-dev/bench/issues/302), uncovered by [PR #301](https://github.com/moq-dev/bench/pull/301)) so exact 2 ms playout waits are rounded identically to `materialize_playout()` (`np.round(..., 6) < MAX_WAIT_MS`) for staged Voice Epoch 4+ and future A/V Epoch 2+, while preserving immutable published A/V Epoch 1 and Voice Epochs 1–3 bit-for-bit (`AGENTS.md` Rule 6).

## Plan

Decided 2026-12-30 (maintainer, `/quest-plan` 24-hour PR audit):

- ✅ Fix `#302` gated by epoch so staged Voice Epoch 4 and future A/V Epoch 2 adopt nanosecond-rounded `unbroken()` consistency with `materialize_playout()`, while active immutable A/V Epoch 1 and published Voice Epochs 1–3 keep their original unrounded check until both cut over (rejected: close `#302` as negligible; mutate active Epoch 1 / Voice Epoch 3 formulas in place in violation of `AGENTS.md` Rule 6).

Implementation steps:

- **Add `round_wait: bool = True` to `grader/audio.py:unbroken()`**:
  - When `round_wait=True` (the canonical default for new epochs and unit oracles), compute `np.round(clock[position + STEP - 1] - clock[position] - (STEP - 1) * 1000 / RATE, 6) < MAX_WAIT_MS`, matching `grader/audio.py:materialize_playout()`.
  - When `round_wait=False`, preserve the exact legacy expression `clock[position + STEP - 1] - clock[position] - (STEP - 1) * 1000 / RATE < MAX_WAIT_MS` for immutable published epochs.
- **Thread `round_wait` through alignment callers without altering published epochs**:
  - Thread `round_wait: bool = True` through `grader/voice/align.py` (`locate()` → `_nodes()`), `grader/voice/full_band.py` (`locate()`), and `grader/audio.py` (`locate()` → `align()` → `measure()`).
  - In `grader/voice/clock.py:_alignment()`, default `round_wait` to `EPOCH >= 4` (and pass `round_wait=EPOCH >= 4` to `full_band_locate()` in `grader/voice/calibrate.py:287`) so published Voice Epochs 1–3 remain bit-for-bit unchanged while staged Voice Epoch 4 uses the rounded rule.
  - In `grader/grade.py` (A/V Epoch 1, active), pass `round_wait=False` explicitly to `audio.measure()` until A/V Epoch 2 (`profiles/epoch-2/`, staged in [Epoch 2 TCP playback and anti-bypass plumbing](/quest/m4/epoch-2-tcp-playback-plumbing.md)) enables `round_wait = epoch >= 2`.
- **Promote oracle test and add epoch-gating coverage**:
  - Remove `@unittest.expectedFailure` from `Sound.test_exact_wait_splits_its_step` in `grader/test_oracles.py` so the oracle verifies exact 2 ms waits across all 100 start times cleanly.
  - Add focused tests in `grader/test_voice.py` and `grader/test_golden.py` confirming `round_wait=True` splits exact 2 ms waits deterministically on Voice Epoch 4 and `round_wait=False` preserves the published Epoch 1 / Voice Epoch 3 behavior.
- **Validation**:
  - Run `python3 -m unittest -v grader.test_oracles grader.test_voice_oracles grader.test_voice grader.test_golden`, `just check`, and `just ci` on Linux.

## Hosts

- linux - A/V and Voice grader and oracle test suites run on Linux

## Closes

- [moq-dev/bench#302](https://github.com/moq-dev/bench/issues/302)

## Related

- [Verify and cut over to Voice Epoch 4](/quest/m3/verify-voice-epoch-4.md) - rehearses Voice Epoch 4 with rounded exact-2 ms wait scoring enabled
- [Epoch 2 TCP playback and anti-bypass plumbing](/quest/m4/epoch-2-tcp-playback-plumbing.md) - wires `round_wait = epoch >= 2` for staged A/V Epoch 2
