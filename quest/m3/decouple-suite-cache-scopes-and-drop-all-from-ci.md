# [M] Decouple A/V and Voice cache scopes and eliminate redundant pre-push runs

## Goal

Eliminate cross-suite and test-only cache invalidation across `quest.toml` (which
currently triggers all 10 live netem gate suites on 53–59% of PRs), stop
double-running `just check` before `just ci`, split `< 1 s` workflow contract
tests out of heavy `[tests.site]`, stop unrelated `flake.lock` bumps from
triggering `voice-moq-native` Cargo builds, move lightweight pure-Python/Node
PR tasks onto `dev_shell = "publish"`, and drop `--all` from `just ci` for
feature-branch pushes while keeping release promotions (`just ci-release`) and
macOS Linux-only checks strictly fail-closed — cutting PR/gate CPU burn by
~40–55 CPU-hours/week and eliminating untouched-suite misses that push `just ci`
past the 10-minute merge ceiling (`kixel-ai/quest#3220`).

## Plan

Decided 2027-01-01 & 2027-01-02 (maintainer & orchestrator, `/quest-plan` from
ClickHouse telemetry audit and Vision update `kixel-ai/quest#3220`):

- ✅ Drop `--all` from `just ci` for feature-branch pushes (decided 2027-01-02 by
  maintainer), guard macOS via `quest test --tier gate --os linux --json`, and
  enforce full-tree Linux `just ci-release` (`quest test --tier release-gate
  --all`) on `release/*` pushes and in `AGENTS.md:21` / `publish/README.md`
  (rejected: keeping `just ci --all`, which ran `voice-moq-native` 168 times in
  3 days with 0.17% fail rate and pushed `just ci` p95 to 17.2 m; keeping a
  separate `just ci-diff` recipe).
- ✅ Decouple `site/test/workflow.test.ts` (`< 1 s`) out of `[tests.site]` into
  its own `[tests.workflow]` (`tier = "pr"`, `dev_shell = "publish"`) task so
  `.github/workflows/**` edits stop triggering full synthetic + Astro `site`
  builds, and drop `flake.lock` from `[tests.voice-moq-native]`'s `paths`
  (Quest already hashes the devShell toolchain via `shell`, so unrelated `moq` /
  Playwright flake bumps stop invalidating Cargo release tests).

- ✅ Break the root-cause Python import coupling between A/V and Voice
  (`runner/common.py`, `grader/audio.py`, `grader/stamp.py`, and
  `adapters/voice_live.py` importing `runner/test_voice.py`) rather than
  relaxing `test_cache.py`, so `test_cache.py` continues to prove cache
  soundness mechanically while stopping pure A/V edits from invalidating all
  7 Voice live suites and vice versa.
- ✅ Keep `DEVICE`, `check_speaker`, and `speaker` available to both suites in
  `runner/common.py` from a suite-neutral reference presentation definition
  (instead of importing `grader.av.registry` in `runner/common.py`), and add a
  regression test in `test_epochs.py` asserting that every A/V `policy.toml`'s
  `[presentation]` table matches those shared constants verbatim.
- ✅ Stop `runner/*.py` and `grader/*.py` wildcards from matching `test_*.py`
  files on unrelated tasks, fixing `adapters/test_build.py:20` to import
  `built` from `runner/build_test_helpers.py` (instead of `runner/test_build.py`)
  and narrowing `paths` explicitly on `test_scans`-checked tasks (`build`,
  `build-live`, `voice-runner`, `shipping-chromium`, `integrity-lint`,
  `install-scripts`) where `test_cache.py` forbids `exclude`.
- ✅ Keep `[tests.voice-moq-native]` (`tier = "pr"`) on `cargo test --locked
  --release` so `voice-moq-native-netem` reuses the warmed release build in the
  shared Cargo target directory instead of double-compiling dependencies in
  both debug and release on `just ci`.
- ✅ Update `AGENTS.md:30` to direct agents to run `just check` while iterating
  and `just ci` once before pushing (since `tier = "gate"` already includes
  `tier = "pr"`), avoiding redundant back-to-back runs.

Implementation steps:

- **Break A/V ↔ Voice Python import coupling**:
  - Move `percentiles()` out of `grader/report.py` (which imports
    `grader.av.registry` at import time) into a suite-neutral module (e.g.,
    `grader/stats.py` or `grader/audio.py`) so `grader/audio.py` no longer
    drags `grader/av/**` and `profiles/epoch-*/**` into every Voice task.
  - Replace `runner/common.py`'s `from grader.av import registry` and
    `POLICY = registry.policy()` with suite-neutral presentation constants
    (`DEVICE = dict(refresh_hz=60, refresh_tolerance_ms=1, audio_output_ms=30,
    audio_tolerance_ms=1)` — or a shared `profiles/presentation.toml` read by
    `runner/common.py`), leaving `DEVICE`, `check_speaker`, and `speaker` in
    `runner/common.py` for both A/V and Voice (`runner/voice/presentation.py`,
    `runner/voice/network.py`). Move A/V-only `POLICY`, `CLIP` (`runner/common.py:20`),
    and `SEEDS` out of `runner/common.py` into `runner/matrix.py` (or
    `runner/av_common.py`), and assert in `test_epochs.py` that every A/V
    `policy.toml`'s `[presentation]` equals `runner.common.DEVICE`.
  - Decouple Voice imports from `grader/audio.py` and `grader/stamp.py`
    (moving Voice-only helpers into `grader/voice/` or suite-neutral modules
    without importing `grader.voice.registry`, `grader.voice.align`, or
    `grader.voice.clock` at top level of A/V-used modules) so A/V tasks stop
    hashing `profiles/voice/**`, `profiles/voice-epoch-*/**`, and
    `grader/voice/**`.
  - Extract the shared Voice test harness helpers imported by
    `adapters/voice_live.py` (`Isolated`, `blame_host`, `fixture_inputs`,
    `grade_evidence`, `graded_by`, `idle_sample`, `judged`) out of the
    1,534-line `runner/test_voice.py` into `runner/voice_test_helpers.py` so
    editing Voice unit tests never invalidates any live Voice netem suite.
  - Update `adapters/test_build.py:20` to import `built` from
    `runner.build_test_helpers` instead of `runner.test_build`.
- **Narrow `quest.toml` path scopes & shells**:
  - Replace over-broad `runner/*.py` and `grader/*.py` globs in `quest.toml`
    with explicit production file lists on `test_scans`-checked tasks (`build`,
    `build-live`, `voice-runner`) and explicit `exclude = ["runner/test_*.py",
    "grader/test_*.py"]` (or explicit production lists) on remaining non-owner
    tasks, and remove cross-suite `profiles/av/**`, `profiles/epoch-*/**`,
    `grader/av/**` paths from all Voice tasks and `profiles/voice*/**`,
    `grader/voice/**` paths from all A/V tasks, verified by
    `python3 -m unittest -v test_cache`.
  - Move pure-Python and Node PR tasks that require neither Chromium nor
    FFmpeg/Rust/Go/ViSQOL/Playwright/mediasoup (`epochs`, `live-slots`,
    `shipping-chromium`, `webrtc-stats`, `chromium-audio`, `chromium-media`,
    `chromium-voice-track`, `chromium-speaker`) onto `dev_shell = "publish"`.
    (Keep `install-scripts` and `chromium-driver` on the default shell because
    they require `BENCH_MEDIASOUP_SFU` and `BENCH_PLAYWRIGHT`.)
  - Extract `site/test/workflow.test.ts` into its own `[tests.workflow]`
    (`tier = "pr"`, `dev_shell = "publish"`, scoped to `.github/workflows/**`,
    `publish/ci/**`, `site/test/workflow.test.ts`, `site/test/fixture.ts`,
    `site/src/lib/data.ts`, `profiles/**`), exclude `workflow.test.ts` from
    `site/test/run`, and remove `.github/workflows/**` from `[tests.site]`'s
    `paths`.
  - Remove `flake.lock` from `[tests.voice-moq-native]`'s `paths` (the Rust
    toolchain is already in the task's `shell` digest; `Cargo.lock` pins all
    crate deps).
- **Diff-scoped `just ci` & fail-closed `just ci-release`**:
  - Update `AGENTS.md:30` to run `just check` during iteration and `just ci`
    once before pushing.
  - Change `justfile:68` to diff-scoped `quest test --tier gate "$@"`.
  - Mark Linux-only netns/netem gate tasks with `os = ["linux"]` in
    `quest.toml`, AND keep a fail-closed non-Linux guard in `just ci` that
    queries `quest test --tier gate --os linux --json` and exits non-zero on
    macOS whenever `include` contains any Linux-only task (preventing silent
    0-task passes when a macOS diff touches `runner/netns.py` or adapters).
  - Add a unified full-tree release-promotion recipe `just ci-release`
    (`quest test --tier release-gate --all "$@"`, which covers `pr`, `gate`,
    `nightly`, and `release-gate`) that keeps today's unconditional Linux-only
    `uname -s` check (exiting non-zero off Linux so a macOS release push can
    never skip `os = ["linux"]` suites), and update `AGENTS.md:21`,
    `publish/README.md`, and `.githooks/pre-push` (detecting `refs/heads/release/*`
    pushes from pre-push stdin) so release promotions ALWAYS run full-tree
    Linux `just ci-release` rather than a diff-scoped command that selects zero
    tasks on `main`.
- **Mechanical proofs in `test_cache.py`**:
  - Add assertions proving pure A/V profile/grader changes do not cover Voice
    live gate tasks, pure Voice profile/grader changes do not cover A/V live
    gate tasks, `.github/workflows/bench.yml` edits cover `workflow` without
    covering `site`, and `runner/test_runner.py` / `grader/test_golden.py`
    edits do not cover unrelated live gate tasks.
- Run `just check` and `just ci` (and `just ci-release` on Linux).

## Hosts

- linux - verifies narrowed gate-tier cache scopes on Linux

## Required

- [Verify and cut over to Voice Epoch 4](/quest/m3/verify-voice-epoch-4.md) - freezes runner, grader, and cache inputs until the rehearsed Epoch 4 cutover completes

## Related

- [Fix macOS publish support, flake publish guard, Worker range/HEAD, and cache scopes](/quest/m3/fix-publish-macos-worker-and-cache-scopes.md) - sibling `test_cache.py` and `quest.toml` hygiene
- [Prune Voice Epoch 3 adapter compat branches and staged test chains](/quest/m3/prune-voice-epoch-3-compat.md) - deletes duplicate `&& BENCH_VOICE_EPOCH=4 ... -kStagedRebind` chains after Epoch 4 cutover
- [Move heavy multi-scenario live netem matrices to async nightly and release-gate tiers](/quest/m3/tier-heavy-live-matrices-and-calibration-async.md) - builds on decoupled cache scopes and shares the `just ci-release` recipe
