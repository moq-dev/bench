# [S] Narrow quest.toml cache scopes, align live test tiers, and drop duplicate Cargo release builds

## Goal

Stop single-file edits from invalidating 14–20 unrelated test tasks, eliminate
duplicate parallel Cargo `--release` compilations in PR tier, and make
`just check` a fast (<30 s) diff-scoped PR inner loop while keeping `just ci`
and `.githooks/pre-push` enforcing the complete gate-tier suite before push.

## Plan

Grounded in static `test_cache.py` blast-radius analysis and 7-day ClickHouse
telemetry (`v_host_gate_runs`, 2026-12-28 audit):
- **Cross-suite invalidation**: editing A/V-only `profiles/epoch-1/policy.toml`
  invalidates **17 tasks including all 8 Voice suites** because Voice tasks list
  `"profiles/**"`; editing `grader/voice/score.py` or `grader/audio.py`
  invalidates **20 tasks including all 8 live adapter suites** even though
  `adapters/voice_live.py` mocks the grader (`@graded_by(keep_capture)`);
  editing `adapters/voice-moq-js/page.js` invalidates A/V-only `build-live`
  because it declares `"adapters/**"`.
- **Overloaded PR tier**: `quest.toml` places **33 of 37 tasks** in `pr` (only 3
  in `gate`) and `just check` passes `--all`, giving `just check` **151.5 s p50
  / 547.1 s p95 wall time** and a **36.5% failure rate**.
- **Duplicate Cargo `--release` builds**: `[tests.voice-moq-native]` (`cargo
  test --locked --release`, 10.3k CPU-s/wk, 3.4–4.6 GiB p95 RAM) and
  `[tests.voice-moq-native-netem]` (`adapters/voice-moq-native/build` → `cargo
  build --locked --release`, 26.6k CPU-s/wk, 5.3–7.1 GiB p95 RAM) both run in
  parallel in PR tier, triggering simultaneous 8–12 GiB Cargo RAM spikes and
  shared `mbx` target-dir lock contention.

Settled decisions (2026-12-28, agent audit):

- ✅ Move the full multi-scenario live netem suites (`voice-moq-js` live,
  `voice-moq-native-netem`, `voice-websocket-tcp-netem`, `voice-webrtc-chrome`
  live, `moq-native` live) to `tier = "gate"`—matching existing
  `voice-webrtc-livekit-live`, `voice-webrtc-pion-live`, and `build-live`—while
  keeping every unit test (`test_evidence.py`, `Manifest`, `RelayDiagnostics`/
  `Clock`/`Hop`/`Ladder`/`Estimates`/`PlaybackStart`/`Decoded`, Go `go test`,
  Rust `cargo test`) in `tier = "pr"` (rejected: keep 55+ real-time live netem
  cells in PR tier).
- ✅ Make `just check` diff-scoped (`quest test --tier pr {{args}}`) instead of
  forcing `--all`, while keeping `just ci` (`quest test --tier gate --all
  {{args}}`) and `.githooks/pre-push` unchanged so zero pre-push/CI coverage is
  lost (rejected: keep `--all` on `just check`).
- ✅ Run `[tests.voice-moq-native]` unit tests in Cargo's debug profile
  (`cargo test --locked`) and keep release-binary coverage in
  `voice-moq-native-netem` (`adapters/voice-moq-native/build`) until
  `/quest/m3/retire-voice-moq-native-crate.md` deletes the crate (rejected: keep
  two parallel `--release` builds).

Implementation steps:

- **Narrow `quest.toml` `paths` and dev shells**:
  - Replace `"profiles/**"` with `"profiles/voice-*/**"` in all Voice tasks and
    `"profiles/epoch-*/**"` in all A/V tasks (also future-proofing for
    `profiles/voice/` and `profiles/av/` once the metric registries land).
  - Scope `[tests.build-live]` to A/V adapter paths (`adapters/moq-js-*`,
    `adapters/moq-native*`, `adapters/moq_relay.py`, `adapters/webrtc-*`,
    `adapters/chromium/**`, `adapters/live_slots.py`, `adapters/test_build.py`,
    `runner/**`, `grader/**`, `profiles/epoch-*/**`, `flake.lock`) instead of
    `"adapters/**"`, updating `test_cache.py:test_scans` accordingly so edits to
    `adapters/voice-*` stop invalidating A/V `build-live`.
  - Extract `_clock` (and the tiny alignment helper used by
    `adapters/voice_live.py` and `adapters/voice-moq-native/test_live.py`) into
    a minimal `grader/voice/clock.py` module, and move `grader/voice/model.py`
    import in `runner/voice/run.py` inside `main()` (where `model_dir()` is
    actually called), so edits to WER/AEC/scoring logic in
    `grader/voice/score.py` stop invalidating mocked-grader live transport
    suites. Update `quest.toml` `paths` for those suites to match their actual
    import graph verified by `test_cache.py`.
  - Set `dev_shell = "publish"` on lightweight tasks that need no runner/media
    toolchain (`quest-check`, `cache-scopes`, `install-scripts`) and extend
    `test_cache.py:test_shell` so doc/quest/package-metadata edits avoid
    evaluating `devShells.default`.
- **Drop duplicate Cargo `--release` build in PR tier**:
  - Change `[tests.voice-moq-native]` in `quest.toml` from
    `cargo test --locked --release --manifest-path adapters/voice-moq-native/Cargo.toml`
    to `cargo test --locked --manifest-path adapters/voice-moq-native/Cargo.toml`.
- **Align PR vs. gate tiers and `just check`**:
  - Split fast unit tests from real-time netem `Live` classes in `quest.toml`:
    - `pr` tier: `moq-native-unit` (all non-`Live` classes in
      `adapters/moq-native/test_adapter.py`), `voice-moq-js-unit`
      (`adapters/voice-moq-js/test_evidence.py`), `voice-webrtc-chrome-unit`
      (`adapters.voice-webrtc-chrome.test_adapter.Manifest`).
    - `gate` tier: `moq-native` (`Live`), `voice-moq-js` (`test_live.py`),
      `voice-moq-native-netem`, `voice-websocket-tcp-netem`,
      `voice-webrtc-chrome` (`Chrome`), alongside existing
      `voice-webrtc-livekit-live`, `voice-webrtc-pion-live`, and `build-live`.
  - Update `justfile` `check` recipe from `quest test --tier pr --all {{args}}`
    to `quest test --tier pr {{args}}` (keep `ci` at
    `quest test --tier gate --all {{args}}` and `.githooks/pre-push` unchanged).
  - Update `test_cache.py` (`entries`, `runtime_inputs`, `test_scans`,
    `test_shell`) so every renamed/split task's full dependency closure is
    strictly checked with zero false negatives.
- **Validation**:
  - Verify `python3 -m unittest -v test_cache` and `quest check` pass.
  - Measure invalidation blast radius with a quick probe on
    `profiles/epoch-1/policy.toml`, `grader/voice/score.py`, and
    `adapters/voice-moq-js/page.js` and confirm cross-suite invalidation drops
    from 17–20 tasks to only genuinely affected suites.
  - Run `just check` and `just ci` on Linux.

## Hosts

- linux - cache-scope checks and full gate-tier live suite verification run on Linux

## Related

- [Scale live capture slots to host capacity and split browser vs. native pools](/quest/m3/scale-live-slots-and-split-pools.md) - removes slot serialization when gate-tier live suites run together
- [Diagnose and fix voice-moq-js memory spikes and live test failures](/quest/m3/fix-voice-moq-js-memory-and-flakes.md) - fixes `voice-moq-js` memory and reliability in gate tier
- [Retire adapters/voice-moq-native into stock moq CLI and drop Cargo from flake.nix](/quest/m3/retire-voice-moq-native-crate.md) - eventually removes the remaining Cargo crate altogether
- [Replace scattered Voice metric and epoch definitions with a single declarative registry](/quest/m3/voice-metric-registry.md) - adds `profiles/voice/` paths cleanly alongside narrowed globs
