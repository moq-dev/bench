# [M] Decouple A/V and Voice cache scopes, drop --all from just ci, and run debug Cargo unit tests

## Goal

Eliminate cross-suite and test-only cache invalidation across `quest.toml` (which
currently triggers all 10 live netem gate suites on 53–59% of PRs), stop `just ci`
from forcing `--all` across untouched tasks, stop double-running `just check`
before `just ci`, and switch `voice-moq-native` PR unit tests from `--release`
to debug mode—cutting PR and gate CPU burn by ~45–60 CPU-hours/week without
weakening any benchmark check or cache-soundness guarantee.

## Plan

Decided 2027-01-01 (agent, `/quest-plan` from 7-day ClickHouse telemetry audit):

- ✅ Break the root-cause Python import coupling between A/V and Voice (`runner/common.py`,
  `grader/audio.py`, `grader/stamp.py`, and `adapters/voice_live.py` importing
  `runner/test_voice.py`) rather than relaxing `test_cache.py`, so `test_cache.py`
  continues to prove cache soundness mechanically while stopping pure A/V edits
  from invalidating all 7 Voice live suites and vice versa.
- ✅ Exclude `runner/test_*.py` and `grader/test_*.py` from non-owner tasks in
  `quest.toml` (verified by `test_cache.py`), so editing `runner/test_runner.py`
  or `grader/test_voice.py` only reruns its own unit test task rather than
  invalidating all 10 live netem suites, `site`, and `publish`.
- ✅ Drop `--all` from `just ci` (`justfile:62`) so `just ci` is diff-scoped via
  `quest test --tier gate "$@"` (matching `just check`), add `just ci-all`
  (`quest test --tier gate --all "$@"`) for explicit full-tree and release-promotion
  checks, and update `AGENTS.md` to recommend `just check` during iteration and
  `just ci` once before pushing (since `tier = "gate"` already includes `tier = "pr"`).
- ✅ Keep `.githooks/pre-push` calling `just ci`; with diff scoping and `task_cache`,
  pushing immediately after a passing `just ci` hits local/remote cache in seconds.
- ✅ Switch `[tests.voice-moq-native]` (`tier = "pr"`) from `cargo test --locked --release`
  to debug `cargo test --locked` (release builds remain in `adapters/compile.py`
  for live captures).

Implementation steps:

- **Break A/V ↔ Voice Python import coupling**:
  - Move `percentiles()` out of `grader/report.py` (which imports `grader.av.registry`
    at import time) into a suite-neutral module (e.g., `grader/stats.py` or
    `grader/audio.py`) so `grader/audio.py` no longer drags `grader/av/**` and
    `profiles/epoch-*/**` into every Voice task.
  - Move A/V-specific globals (`POLICY = registry.policy()`, `SEEDS`, `DEVICE`,
    `check_speaker`, `speaker`) out of `runner/common.py` into an A/V-only module
    (e.g., `runner/av_common.py` or `runner/matrix.py` / `runner/presentation.py`)
    so `runner/common.py` holds only genuinely suite-independent primitives
    (`ROOT`, `MOQ_REV`, `staged`, `selectors`, `selected_seeds`, `Diagnostic`,
    `fingerprint`, `verify_files`, `reports`, `summarize`, `PIN`) and never
    imports `grader.av.registry`.
  - Decouple Voice imports from `grader/audio.py` and `grader/stamp.py` (either
    split Voice-only helpers into `grader/voice/` or keep cross-suite helpers
    in suite-neutral modules without importing `grader.voice.registry` or
    `grader.voice.align` / `clock` at top level of A/V-used modules) so A/V
    tasks stop hashing `profiles/voice/**`, `profiles/voice-epoch-*/**`, and
    `grader/voice/**`.
  - Extract the shared Voice test harness helpers imported by `adapters/voice_live.py`
    (`Isolated`, `blame_host`, `fixture_inputs`, `grade_evidence`, `graded_by`,
    `idle_sample`, `judged`) out of the 1,534-line `runner/test_voice.py` into
    `runner/voice_test_helpers.py` so editing Voice unit tests never invalidates
    any live Voice netem suite.
- **Narrow `quest.toml` path scopes & shells**:
  - Replace over-broad `runner/*.py` and `grader/*.py` globs in `quest.toml`
    (or add `exclude = ["runner/test_*.py", "grader/test_*.py"]` on non-owner
    tasks) and remove cross-suite `profiles/av/**`, `profiles/epoch-*/**`,
    `grader/av/**` paths from all Voice tasks and `profiles/voice*/**`,
    `grader/voice/**` paths from all A/V tasks, verified by `python3 -m unittest -v test_cache`.
  - Move pure-Python and Node PR tasks that need neither Chromium nor FFmpeg/Rust/Go/ViSQOL
    (`epochs`, `install-scripts`, `live-slots`, `shipping-chromium`, `webrtc-stats`,
    `chromium-driver`, `chromium-audio`, `chromium-media`, `chromium-voice-track`,
    `chromium-speaker`) onto `dev_shell = "publish"`.
  - Change `[tests.voice-moq-native]` (`quest.toml:233`) from
    `cargo test --locked --release` to `cargo test --locked`.
- **Drop `--all` from `just ci` and add `just ci-all`**:
  - Update `justfile:62` from `quest test --tier gate --all "$@"` to
    `quest test --tier gate "$@"`, and add a `ci-all` recipe running
    `quest test --tier gate --all "$@"` for release promotion (`publish/README.md`).
  - Mark Linux-only netns/netem gate tasks explicitly with `os = ["linux"]` in
    `quest.toml` so diff-scoped `just ci` on macOS passes cleanly for pure
    `quest/`/`site/`/`publish/` diffs while failing closed when a diff touches
    any Linux-only gate task (instead of blocking every macOS push unconditionally).
  - Update `AGENTS.md:30` to direct agents to run `just check` while iterating
    and `just ci` once before pushing (not `just check` followed by `just ci`).
  - Add a unit test in `test_cache.py` asserting that pure A/V profile/grader
    changes do not cover Voice live gate tasks, pure Voice profile/grader changes
    do not cover A/V live gate tasks, and `runner/test_runner.py` /
    `grader/test_golden.py` edits do not cover unrelated live gate tasks.
- Run `just check` and `just ci`.

## Hosts

- linux - verifies narrowed gate-tier cache scopes on Linux

## Required

- [Verify and cut over to Voice Epoch 4](/quest/m3/verify-voice-epoch-4.md) - freezes runner, grader, and cache inputs until the rehearsed Epoch 4 cutover completes

## Related

- [Fix macOS publish support, flake publish guard, Worker range/HEAD, and cache scopes](/quest/m3/fix-publish-macos-worker-and-cache-scopes.md) - sibling `test_cache.py` and `quest.toml` hygiene
- [Prune Voice Epoch 3 adapter compat branches and staged test chains](/quest/m3/prune-voice-epoch-3-compat.md) - deletes duplicate `&& BENCH_VOICE_EPOCH=4 ... -kStagedRebind` chains after Epoch 4 cutover
- [Move heavy multi-scenario live netem matrices and all-epoch calibration to async tiers](/quest/m3/tier-heavy-live-matrices-and-calibration-async.md) - builds on decoupled cache scopes to tier heavy live matrices async
