# [S] Gate Voice corpus calibration in quest.toml gate tier

## Goal

Promote `grader/voice-calibrate --verify` from `nightly` into the path-scoped
`gate` tier in `quest.toml`, verifying both the active Voice epoch and any
staged Voice epoch on every host that runs `just ci` (ordered after live
captures to avoid CPU contention), and document the `x86_64-linux` verification
requirement for Voice policy/pilot changes so cross-architecture ViSQOL or
alignment regressions (like `#332` introduced by PR `#279`) are caught before
merge while unrelated PRs remain cached.

## Plan

Decided 2026-12-31 (maintainer, `/quest-plan` from 2026-12-31 UTC 24h PR audit):

- ✅ Gate `grader/voice-calibrate --verify` in `quest.toml`'s `gate` tier for
  both active and staged Voice epochs while keeping `#337`'s pilot calibration
  approach, rather than keeping calibration `nightly`-only or reworking ViSQOL
  scoring (pilot cancellation already failed empirically in
  `grader/voice/score.py` because codec-reshaped pilot residue makes 16 kbps
  Opus outscore time-stretched 32 kbps VOIP).

Implementation steps:

- **Support active + staged verification in `grader/voice/calibrate.py` /
  `grader/voice-calibrate`**:
  - Add a `--all-epochs` (or `--active-and-staged`) mode in
    `grader/voice/calibrate.py` that runs `--verify` for `ACTIVE` and (when
    `STAGED` is set in `profiles/voice/epochs.toml`) for `STAGED` without
    hardcoding epoch numbers in `quest.toml`, so Voice Epoch 4 cutover and
    future Voice Epoch 5 staging require zero `quest.toml` edits.
  - Keep calibration output paths distinct per epoch (e.g.
    `.tmp/voice-calibrate/verify-epoch-<n>.json`) so running both epochs in one
    command does not clobber the first report, and update `--output` help text
    in `grader/voice/calibrate.py` to match.
- **Promote and schedule `voice-corpus-live` in `quest.toml`**:
  - Change `[tests.voice-corpus-live]` in `quest.toml` from `tier = "nightly"`
    to `tier = "gate"` and point `run` at the active+staged mode.
  - Order `voice-corpus-live` after the main-phase real-time live Voice suites
    (e.g. `after = ["voice-webrtc-pion-live", "voice-moq-native-netem",
    "voice-staged-live"]`, since `phase = "fast"` suites already finish before
    main-phase tasks start) so its 6-worker ViSQOL/ASR workload never starves
    live netem captures, and record its measured runtime in `## Validation`.
  - Keep all existing `paths` on `[tests.voice-corpus-live]` (`quest.toml:160`,
    including `grader/av/**`, `grader/registry.py`, `profiles/epoch-*/**`, and
    `profiles/av/**` required by `test_cache.py` via `grader/report.py`) and
    add `flake.lock` so `libopus`/`visqol` pin bumps also invalidate the cache.
  - Check whether installed `quest` supports a per-test `arch` / `platform`
    gate constraint; because `just ci` otherwise caches per host architecture
    (meaning a PR run solely on `aarch64-linux` still does not execute the
    `x86_64-linux` pass automatically), document in `grader/README.md` that
    Voice policy/pilot/calibrator PRs must run `just ci` (or
    `just voice-verify`) on `x86_64-linux` before merge and update
    `grader/README.md` to reflect the `gate`-tier status and per-epoch output
    path.
- **Tests & validation**:
  - Confirm `python3 -m unittest -v test_cache` passes with the updated paths
    and command.
  - Add a unit test in `grader/test_voice.py` covering the multi-epoch
    invocation helper (active-only vs. active + staged selection) and distinct
    per-epoch output paths.
  - Run `just check` and `just ci` on `x86_64-linux` (verifying
    `voice-corpus-live` passes cleanly for both active Epoch 3 and staged
    Epoch 4 after `#337`).

## Hosts

- x86_64 - verifies floating-point `libopus` + ViSQOL separation matching the `nixos` benchmark host
- linux - full `just ci` gate verification runs on Linux

## Related

- [Verify and cut over to Voice Epoch 4](/quest/m3/verify-voice-epoch-4.md) - Voice Epoch 4 cutover gated on `#332` calibration
- [moq-dev/bench#332](https://github.com/moq-dev/bench/issues/332) - x86_64-linux Voice Epoch 4 ViSQOL calibration failure that motivated gating calibration
