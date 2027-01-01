# [S] Lock published schemas, fix grader dispatch and validation bugs, and unify registries

## Goal

Mechanically lock published `schema.toml` metric bounds, coverage pairings, and
`epochs.toml` declarations in `profiles/LOCK.json` (`AGENTS.md` Rule 6), fix
formula-neutral bugs in `test_epochs.py`, `grader/grade.py`, `grader/report.py`,
`grader/av/registry.py`, `grader/voice/{calibrate,clock,score}.py`, and
`runner/stamped.py`, and unify the duplicated A/V and Voice registry and audio
clock parsers without altering any published epoch's numeric scores.

## Plan

Decided 2026-12-31 (orchestrator, `/quest-plan` from repo-wide read-only bug
hunt):

- ✅ Split formula-neutral grader/registry/schema-lock fixes into this `m3`
  quest and defer formula-changing alignment/downlink fixes to
  `/quest/m4/add-grader-oracles-and-staged-alignment-fixes.md` so published
  Epoch 1 and Voice Epochs 1/3/4 remain 100% score-identical (rejected: mixing
  epoch-gated formula changes with schema locks and registry cleanup).
- ✅ Keep `test_epochs.py` locking canonical resolved schema projections in
  `profiles/LOCK.json` (each published epoch's `epochs.toml` entry and resolved
  `metrics`/`columns`/`quick` tables) rather than hashing raw `schema.toml`, so
  staged epochs can still append new `since_schema` metrics while published
  bounds and Rule 6 `with` pairings become strictly immutable (rejected:
  hashing raw `schema.toml`, which would block staging new epochs).
- ✅ Defer removing import-time epoch globals (`POLICY`, `EPOCH`, `ROWS`,
  `VOICE_EPOCH`) and `os.execve()` restarts until after Epoch 2/4 cutovers
  settle, avoiding repo-wide churn across in-flight PRs `#335` and `#339`
  (fixing concrete split-brain dispatch bugs in `grader/grade.py` and
  `runner/quick.py` directly instead).

Implementation steps:

- **Lock published schemas & fix `test_epochs.py` staged-epoch handling**:
  - In `test_epochs.py:25-50`, enumerate locked A/V epochs via
    `grader.av.registry.EPOCHS` filtered by `<= av_registry.ACTIVE` (matching
    Voice) instead of `range(1, av.EPOCH + 1)`, AND in `test_active_profiles`
    compare both `(voice.EPOCH, voice.SCHEMA_VERSION)` against
    `registry.SELECTED` and `(av.EPOCH, av.SCHEMA_VERSION)` against
    `av_registry.SELECTED` (while separately asserting `ACTIVE in EPOCHS` for
    both suites) so both `BENCH_AV_EPOCH=2` and `BENCH_VOICE_EPOCH=4` pass
    `test_epochs` cleanly.
  - Validate `profiles/av/epochs.toml` alongside `profiles/voice/epochs.toml`.
  - Snapshot canonical SHA-256 digests of every published epoch's resolved
    schema projection (`epochs.toml` record, `metrics(epoch.schema_version)`,
    `columns`, `quick`, including `min`/`max`/`nullable`/`better`/`with`
    coverage pairings) in `profiles/LOCK.json` and fail closed in
    `test_epochs.py` if any published projection changes.
- **Fix concrete formula-neutral grader & cache bugs**:
  - `grader/grade.py:19-21,79,115,135`: default `epoch` to
    `registry.SELECTED.number` and fail closed if an explicit `epoch` disagrees
    with `registry.SELECTED.number` (matching `grader/voice/clock.py:15,137`),
    eliminating split-brain alignment vs `report.serialize()` epochs.
  - `grader/voice/calibrate.py:660`: default `--cache` to
    `grader.stamp.default_cache()` (honoring `BENCH_CACHE_DIR` /
    `XDG_CACHE_HOME`) instead of hardcoding `~/.cache/moq-bench`.
  - `runner/stamped.py:129-131`: read `rir_asset_id` from
    `policy["scenarios"]["aec"]["rir_asset_id"]` (instead of nonexistent
    top-level `policy.get("rir_asset_id")`) so RIR changes invalidate the
    stamped Voice cache key.
  - `grader/report.py:62-72` & `grader/av/registry.py:67,98-129`: delegate A/V
    `report.serialize()` validation to `av.registry.validate()` (catching
    out-of-bounds `vmaf`/`visqol_mos`/`effective_fps`, negative `max_freeze_ms`,
    or non-int `underruns`), reject `report["video"]["recovery"] = None` in
    `av/registry.py:validate()`, and normalize bare string `chart` entries
    (matching `voice/registry.py:_charts()`).
  - `grader/voice/clock.py:83-85`: validate `isinstance(chunk, dict)` in
    `_receipts()` so malformed elements raise `ValueError` instead of
    `AttributeError`.
    (The `aec_segment` `"residual echo"` shadowing fix in
    `grader/voice/score.py:645` changes `voice-timeline.jsonl` output and is
    therefore gated strictly to Voice Epoch 5+ in
    `/quest/m6/voice-epoch-5-grader-fixes.md` so published Voice Epochs 1, 3,
    and 4 remain 100% immutable per Rule 6.)
- **Unify duplicated registries/clocks and prune dead code in `grader/`**:
  - Refactor `grader/voice/registry.py` to consume `Epoch`, `epochs`,
    `choose_epoch`, and `ordered` from `grader/registry.py` instead of
    duplicating all four verbatim, and share common schema validation helpers
    with `grader/av/registry.py` (including passing explicit `schema` to A/V
    `validate()`).
  - Share one core 48 kHz audio-clock parser between `grader/grade.py:clocks()`
    and `grader/voice/clock.py:_handoffs()` with an `allow_before_origin` flag.
  - Replace hardcoded `scenario == "aec"` and
    `scenario.partition("-max-")[0] == "nat-rebind"` checks in
    `grader/voice/score.py` and `grader/voice/report.py` with
    `registry.kind_of(epoch, profile)`.
  - Delete dead legacy code in `grader/voice/score.py`: unused multi-turn
    branch in `_turn_intelligibility()`, dead `turns`/`utterances`/
    `high_stakes_entities`/`speech_activity` keys and discarded 3rd return value
    of `_entities()`, dead `"stamped_path"` fallbacks, unused `duration_ms`
    parameter in `_word_times()`, duplicate `render_tap`/`timestamps.json`
    checks, and redundant `np.searchsorted` match reconstruction (return
    `matches` from `score_downlink()` directly).
- Add regression tests in `test_epochs.py`, `grader/test_av_registry.py`,
  `grader/test_golden.py`, and `grader/test_voice.py` covering every fixed bug
  and confirming published Epoch 1 / Voice Epochs 1 & 3 golden outputs are
  unchanged.
- Run `just check` and `just ci`.

## Related

- [Verify and cut over to Voice Epoch 4](/quest/m3/verify-voice-epoch-4.md) - touches `profiles/LOCK.json` and `grader/voice/calibrate.py`
- [Add missing grader randomized oracles and gate A/V Epoch 2 alignment fix](/quest/m4/add-grader-oracles-and-staged-alignment-fixes.md) - companion A/V Epoch 2+ alignment fix and randomized oracles
- [Gate Voice Epoch 5 alignment, downlink grid, underruns, and AEC timeline fixes](/quest/m6/voice-epoch-5-grader-fixes.md) - companion Voice Epoch 5+ formula and `aec_segment` fixes

## Required

- [Verify and cut over to Voice Epoch 4](/quest/m3/verify-voice-epoch-4.md) - freezes grader and schema inputs until the rehearsed Epoch 4 cutover completes
