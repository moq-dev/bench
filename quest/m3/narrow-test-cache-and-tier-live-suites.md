# [S] Narrow quest.toml cache scopes, serialize Cargo builds, and tier live suites

## Goal

Eliminate unnecessary cross-suite `quest.toml` cache invalidations, stop
parallel `voice-moq-native` Cargo `--release` runs from colliding on CPU and
RAM without adding a second debug dependency build, route lightweight checks to
`devShells.publish`, and apply the maintainer's chosen PR-vs-gate tiering for
live netem suites while keeping `just ci` and `.githooks/pre-push` enforcing the
complete gate suite.

## Plan

Grounded in static `test_cache.py` dependency analysis and 7-day ClickHouse
telemetry (`v_host_gate_runs`, 2026-12-28 audit):
- **Cross-suite invalidation**:
  - `runner/voice/matrix.py:13`, `runner/bundle.py:16`, and
    `runner/presentation.py:10` all import `runner/matrix.py` (which reads
    `profiles/epoch-1/{policy,scenarios}.toml` at import), forcing Voice tasks
    to cover `profiles/**` (including `profiles/epoch-1/scenarios.toml`).
    Meanwhile A/V-only tasks (`build-live`, `moq-native`) cover `profiles/**`
    and `adapters/**`, so editing `adapters/voice-moq-js/page.js` invalidates
    A/V-only `build-live` and editing Voice policies invalidates A/V tasks.
  - `grader/voice/__init__.py:3` re-exports `.score`, `grader/audio.py:111`
    imports `_unstamp` from `.voice.score`, `runner/batch.py:137` imports
    `manifests` from `grader.voice.score`, and `runner/voice/presentation.py:7`
    plus all 6 mocked-grader Voice live suites import `_clock`/`_alignment`
    from `grader.voice.score`. As a result, editing `grader/voice/score.py`
    (WER/AEC/report logic) invalidates **20 tasks including all 8 live adapter
    suites**, even though `adapters/voice_live.py` mocks the grader
    (`@graded_by(keep_capture)`).
- **Overloaded PR tier**: `quest.toml` places **33 of 37 tasks** in `pr` (only 3
  in `gate`) and `just check` passes `--all`, giving `just check` **151.5 s p50
  / 547.1 s p95 wall time** and a **36.5% failure rate**.
- **Parallel Cargo `--release` contention**: `[tests.voice-moq-native]` (`cargo
  test --locked --release`, 10.3k CPU-s/wk, 3.4–4.6 GiB p95 RAM) and
  `[tests.voice-moq-native-netem]` (`adapters/voice-moq-native/build` → `cargo
  build --locked --release`, 26.6k CPU-s/wk, 5.3–7.1 GiB p95 RAM) currently run
  side by side, contending on the shared `mbx` target dir and spiking 8–12 GiB
  RAM simultaneously. Switching unit tests to debug would compile the MoQ/Tokio
  dependency tree twice on a cold cache, so keeping `--release` for both and
  serializing them via `after` avoids both double compilation and simultaneous
  memory spikes.

Settled decisions (2026-12-28, agent audit & review round 1):

- ✅ Keep `--release` for both `[tests.voice-moq-native]` and
  `[tests.voice-moq-native-netem]` so Cargo reuses one compiled MoQ/Tokio
  dependency tree in the shared `mbx` target dir, and serialize
  `voice-moq-native-netem` with `after = ["voice-moq-native"]` in `quest.toml`
  so they never contend simultaneously (rejected: run `voice-moq-native` in
  debug profile, which forces a second cold dependency build in `just ci`).
- ✅ Sever the transitive import edges cleanly in code before narrowing
  `quest.toml` `paths`, keeping `test_cache.py:test_dependencies` strictly
  enforced with zero weakened scope checks (rejected: weaken `test_cache.py`).
  Note: `runner/voice/presentation.py` genuinely reads the reference speaker's
  `audio_output_ms` / `audio_tolerance_ms` from `profiles/epoch-1/policy.toml`
  (via `runner/presentation.py`), so Voice tasks retain
  `"profiles/epoch-1/policy.toml"` while dropping
  `"profiles/epoch-1/scenarios.toml"` and A/V-only `runner/matrix.py` until
  Voice Epoch 4 or a shared policy file decouples it.
- ✅ Route lightweight non-runner tasks that need no default-shell env vars
  (`quest-check`, `cache-scopes`) to `dev_shell = "publish"` so doc/quest edits
  skip evaluating `devShells.default` (keep `install-scripts` on the default
  shell because `adapters/test_install_scripts.py:16-17` reads
  `BENCH_LIVEKIT_CLIENT` and `BENCH_MEDIASOUP_SFU`).

Implementation steps:

- **Sever unnecessary cross-suite Python import edges**:
  - Extract suite-independent primitives (`ROOT`, `MOQ_REV`, `Presentation`,
    `Diagnostic`, `diagnostic_flags`, `diagnostic_source_identity`,
    `selected_seeds`, `staged`, `fingerprint`, `reports`, `summarize`, and
    `DEVICE`/`check_speaker`/`speaker`) out of `runner/matrix.py` and
    `runner/bundle.py` into small shared modules (e.g., `runner/common.py`
    reading only `profiles/epoch-1/policy.toml` for `DEVICE`, without loading
    `profiles/epoch-1/scenarios.toml` or A/V `ROWS`), and repoint
    `runner/voice/{matrix,run,presentation,contract,bundle}.py` to them so
    Voice no longer imports `runner/matrix.py`, `runner/bundle.py`, or
    `profiles/epoch-1/scenarios.toml`.
  - Extract `_clock`, `_unstamp`, `_alignment`, and `manifests` (zero
    dependency on ASR/WER/AEC scoring) out of `grader/voice/score.py` into
    `grader/voice/clock.py` (or `manifests` directly into `runner/batch.py`),
    empty `grader/voice/__init__.py` (nothing in the repo imports from
    `grader.voice` directly—every caller imports submodules), move
    `from grader.voice.model import model_dir` in `runner/voice/run.py` inside
    `main()`, and repoint `grader/audio.py:111`,
    `runner/voice/presentation.py:7`, `runner/batch.py:137`,
    `adapters/voice_live.py:25`, `adapters/voice-moq-js/test_live.py:12`,
    `adapters/voice-moq-native/test_live.py:18`,
    `adapters/voice-webrtc-chrome/test_adapter.py:14`, and
    `adapters/voice-webrtc-livekit/test_live.py:11`.
- **Narrow `quest.toml` `paths`, `dev_shell`, and serialize Cargo release**:
  - Narrow A/V-only tasks (`build-live`, `moq-native`) from `"profiles/**"` to
    `"profiles/epoch-*/**"`, and narrow Voice tasks from `"profiles/**"` to
    `["profiles/voice-*/**", "profiles/epoch-1/policy.toml"]`.
  - Scope `[tests.build-live]` to A/V adapter paths (`adapters/moq-js-*`,
    `adapters/moq-native*`, `adapters/moq_relay.py`, `adapters/webrtc-*`,
    `adapters/chromium/**`, `adapters/live_slots.py`, `adapters/test_build.py`,
    `runner/**`, `grader/**`, `profiles/epoch-*/**`, `flake.lock`) instead of
    `"adapters/**"`, updating `test_cache.py:test_scans` so edits under
    `adapters/voice-*` stop invalidating A/V `build-live`.
  - Replace `"grader/voice/**"` in mocked-grader live suites (`voice-moq-js`,
    `voice-moq-native-netem`, `voice-websocket-tcp-netem`,
    `voice-webrtc-chrome`, `voice-webrtc-livekit-live`,
    `voice-webrtc-pion-live`, `voice-netem`, `voice-runner`, `moq-native`,
    `batch`, `chromium-room`) with only the `grader/voice/*.py` modules their
    import closures actually load (`align.py`, `clock.py`, `report.py`,
    `rir.py` as needed), verified automatically by `test_cache.py`.
  - Set `dev_shell = "publish"` on `quest-check` and `cache-scopes` (updating
    `test_cache.py:test_shell`, while keeping `install-scripts` on the default
    shell for `BENCH_LIVEKIT_CLIENT` / `BENCH_MEDIASOUP_SFU`).
  - Add `after = ["voice-moq-native"]` to `[tests.voice-moq-native-netem]` in
    `quest.toml` (keeping `--release` on both).
- **Apply the maintainer's chosen PR-vs-gate tiering (`## Waiting`)**:
  - Implement whichever option the maintainer selects below for the 5 heavy
    live netem suites (`voice-moq-js`, `voice-moq-native-netem`,
    `voice-websocket-tcp-netem`, `voice-webrtc-chrome`, `moq-native` live) and
    `justfile`'s `just check` `--all` flag, splitting fast unit classes
    (`test_evidence.py`, `Manifest`, non-`Live` `moq-native` tests) into `pr`
    tier if live matrices move to `gate`, and updating `test_cache.py`
    accordingly.
- **Validation**:
  - Verify `python3 -m unittest -v test_cache` and `quest check` pass.
  - Probe `test_cache.covers` on `grader/voice/score.py`,
    `profiles/epoch-1/scenarios.toml`, `profiles/voice-epoch-3/policy.toml`,
    and `adapters/voice-moq-js/page.js` to confirm cross-suite invalidation
    drops as expected.
  - Run `just check` and `just ci` on Linux.

## Waiting

- Maintainer: How should PR-tier `just check` handle the 5 heavy multi-scenario live netem suites (`voice-moq-js`, `voice-moq-native-netem`, `voice-websocket-tcp-netem`, `voice-webrtc-chrome`, `moq-native` live)? Today `pr` holds 33 of 37 tasks and `just check` passes `--all`, making `just check` take 151.5 s p50 / 547.1 s p95 with a 36.5% fail rate, while `just ci` (gate tier, `--all`) still runs before every push via `.githooks/pre-push`.
  - Move full live netem suites to `gate` tier, keep unit tests in `pr`, and drop `--all` from `just check` (Recommended) - makes `just check` a <30 s diff-scoped inner loop matching `voice-webrtc-livekit-live`, `voice-webrtc-pion-live`, and `build-live` in `gate`, while `just ci` / pre-push still runs the full gate suite
  - Move full live netem suites to `gate` tier, keep unit tests in `pr`, and keep `--all` on `just check` - preserves full-repo `just check` caching checks while still taking the 5 heavy live matrices out of PR tier
  - Keep one live smoke cell per adapter in `pr` tier and move the full multi-scenario matrices to `gate` (keeping `--all` on `just check`) - keeps real netns smoke coverage in `just check` at modest extra wall-clock and slot cost
  - Keep all 5 live netem suites in `pr` tier and keep `--all` on `just check` - land only the zero-tradeoff cache-scope narrowing, `dev_shell = "publish"`, and Cargo serialization

## Hosts

- linux - cache-scope checks and full gate-tier live suite verification run on Linux

## Related

- [Scale live capture slots to host capacity and split browser vs. native pools](/quest/m3/scale-live-slots-and-split-pools.md) - removes slot serialization when live suites run together
- [Diagnose and fix voice-moq-js memory spikes and live test failures](/quest/m3/fix-voice-moq-js-memory-and-flakes.md) - fixes `voice-moq-js` memory and reliability
- [Retire adapters/voice-moq-native into stock moq CLI and drop Cargo from flake.nix](/quest/m3/retire-voice-moq-native-crate.md) - eventually removes the remaining Cargo crate altogether
- [Replace scattered Voice metric and epoch definitions with a single declarative registry](/quest/m3/voice-metric-registry.md) - adds `profiles/voice/` paths cleanly alongside narrowed globs
