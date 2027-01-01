# [S] Gate Voice Epoch 5 alignment, downlink grid, underruns, and AEC timeline fixes

## Goal

Fix four verified Voice grader formula and timeline bugs—`_spliced()` ignoring
clock stalls, `score_downlink()` using `active.any()` instead of
`_active_steps()`, empty-WAV vs all-zero-WAV uplink `underruns` disagreement,
and `aec_segment` shadowing `"residual echo"` with `"far-end-only"`—strictly
gated to staged Voice Epoch 5+ (`AGENTS.md` Rule 6) before Voice Epoch 5 cuts
over, leaving published Voice Epochs 1, 3, and 4 byte-identical.

## Plan

Decided 2026-12-31 (orchestrator, `/quest-plan` from repo-wide read-only bug
hunt):

- ✅ Gate all four Voice grader formula/timeline fixes strictly to staged Voice
  Epoch 5+ in this dedicated `m6` quest (ordered after
  `/quest/m6/voice-epoch-5-bufferbloat.md` stages `profiles/voice-epoch-5/` and
  required by `/quest/m6/verify-voice-epoch-5.md` before cutover) so published
  Voice Epochs 1, 3, and 4 remain 100% immutable per `AGENTS.md` Rule 6
  (rejected: editing ungated `grader/voice/score.py` and changing published
  Voice Epoch 3/4 outputs).
- ✅ Bump the Voice Epoch 5 `schema_version` in both
  `profiles/voice/epochs.toml` and `profiles/voice-epoch-5/policy.toml` with
  these scoring changes, then update the schema projection and tests so resumed
  captures cannot mix pre-fix and post-fix formulas.

Implementation steps:

- **Enable `check_splice_clock=True` for Voice Epoch 5+**
  (`grader/voice/score.py` & `grader/voice/align.py`):
  - Pass `check_splice_clock=(EPOCH >= 5)` when calling `align.locate()` so
    voiced-speech dropped packets across `>= 2 ms` clock stalls no longer earn
    false coverage/latency credit in Voice Epoch 5+, while Voice Epochs 1–4
    keep `check_splice_clock=False`.
- **Align `score_downlink()` `ttfa_ms` / `added_delay_ms` to `_active_steps()`
  for Voice Epoch 5+** (`grader/voice/score.py:365`):
  - When `EPOCH >= 5`, build `received` from `steps[tick]` (`>= 50%` active)
    instead of `active[tick * audio.STEP : (tick + 1) * audio.STEP].any()`,
    matching `speech_coverage_pct`, `_interruptions()`, and uplink's
    `end_of_turn_ms` grid so `ttfa_ms`/`added_delay_ms` never anchor to
    sub-threshold pre-onset bleed or appear non-null when
    `speech_coverage_pct == 0.0`.
- **Unify empty-WAV and all-zero-WAV uplink `underruns` for Voice Epoch 5+**
  (`grader/voice/score.py:288`):
  - When `EPOCH >= 5`, remove the `if len(capture)` short-circuit so an empty
    uplink WAV runs `_interruptions()` (which already handles `len(capture) == 0`)
    and receives the same `underruns` count as a browser stack emitting
    all-zero PCM on a 100% uplink outage.
- **Unshadow `"residual echo"` in `voice-timeline.jsonl` for Voice Epoch 5+**
  (`grader/voice/score.py:631-633,645`):
  - When `EPOCH >= 5`, write `aec_segment=phases[i]` instead of
    `"far-end-only" if far[i] else phases[i]` (where `residual <= far`
    currently makes `"residual echo"` 100% unreachable), preserving Voice
    Epochs 1–4 timeline labels untouched.
- **Tests**:
  - Add Epoch 5+ tests in `grader/test_voice.py` and
    `grader/test_voice_oracles.py` verifying all four fixes on staged Epoch 5
    while asserting that Voice Epochs 1, 3, and 4 outputs remain identical.
- Run `just check` and `just ci`.

## Required

- [Stage Voice Epoch 5 competing-TCP bufferbloat scenarios](/quest/m6/voice-epoch-5-bufferbloat.md) - Voice Epoch 5 must exist in `profiles/voice/epochs.toml` before Epoch 5+ grader branches can be selected and tested
- [Add missing grader randomized oracles and gate A/V Epoch 2 alignment fix](/quest/m4/add-grader-oracles-and-staged-alignment-fixes.md) - adds the `check_splice_clock` hook in `grader/voice/align.py`
- [Verify and cut over to Voice Epoch 4](/quest/m3/verify-voice-epoch-4.md) - freezes grader inputs until the rehearsed Epoch 4 cutover completes

## Related

- [Verify and cut over to Voice Epoch 5](/quest/m6/verify-voice-epoch-5.md) - requires this quest before Voice Epoch 5 rehearsal and cutover
- [Lock published schemas, fix grader dispatch and validation bugs, and unify registries](/quest/m3/lock-published-schemas-and-unify-grader-registries.md) - companion formula-neutral grader/registry cleanup
