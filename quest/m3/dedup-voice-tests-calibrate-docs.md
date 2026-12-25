# [S] Consolidate Voice live tests, trim calibrate.py to --verify, and remove duplicate README prose

## Goal

Migrate the remaining copy-pasted Voice live test harnesses onto
`adapters/voice_live.py`, remove the one-shot `--compare-checkpoints` ASR
selector from `grader/voice/calibrate.py`, and trim stale or code-duplicated
prose across READMEs while keeping all active verification helpers and
non-obvious engineering rationale.

## Plan

Decided 2026-12-24 (maintainer, `/quest-plan`):

- ✅ Migrate copy-pasted Voice live tests onto `adapters/voice_live.py`, trim
  `grader/voice/calibrate.py` to `--verify` only, and cut duplicate README
  prose (rejected: keep `--compare-checkpoints`; drop cleanup).
- ✅ Keep what is genuinely useful: retain `concealed_opus`, `time_stretch`,
  and `verify_table` in `grader/voice/calibrate.py` (all actively exercised by
  `just voice-verify` / `quest.toml`'s nightly `voice-corpus-live` check to
  validate NetEq time-stretch and Opus PLC rejection), and retain non-obvious
  engineering rationale in READMEs (`gso_max_segs 1`, `tbf` UDP segmentation,
  Opus `voip` vs `audio` bias, and presentation planes).

Implementation steps:

- Refactor `adapters/voice-moq-js/test_live.py` and
  `adapters/voice-webrtc-chrome/test_adapter.py` to subclass
  `adapters.voice_live.Live` instead of duplicating synthetic corpus stamping,
  runner patching, thread pools, and alignment checks.
- Delete the one-off `--compare-checkpoints` path (`CHECKPOINTS`, `CORRUPTIONS`,
  `corrupt`, `unpack`, `recognize`, `_spawn`, `comparison_clips`,
  `score_checkpoint`, `compare_checkpoints`, `comparison_table`, and
  `--recognize`) from `grader/voice/calibrate.py`, switch `verify()` (line 597)
  to call `model_dir(cache)` from `grader/voice/model.py` directly so the
  active recognizer unpacks without `CHECKPOINTS`, and update
  `grader/test_voice.py` and `grader/README.md`.
- Trim verbatim contract restatements and redundant matrix/flag tables in
  `runner/README.md`, `grader/README.md`, `publish/README.md`, and surviving
  `adapters/*/README.md` so code/TOML stays the single source of truth.
- Run `just check`, `just ci`, and `just voice-verify` (`grader/voice-calibrate --verify`)
  to prove `--verify` stays green end-to-end.

## Hosts

- linux - live Voice adapter tests run on Linux

## Related

- [moq-dev/bench#142](https://github.com/moq-dev/bench/issues/142) - replace `compilers()` polling with PATH stubs in Voice live tests (easier once live tests share `voice_live.py`)
