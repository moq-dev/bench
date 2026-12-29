# [S] Speed up single-threaded grader, voice-corpus, and publish unit tests

## Goal

Cut p50 wall-clock time of the three slowest single-threaded PR unit test suites
(`voice-corpus` 88–102 s, `publish` 47–74 s, `grader` 38–53 s) materially
(target: <20 s each on `azure-arm` / `desktop`, ~2–4× speedup overall) while
preserving every existing behavioral assertion, determinism check, and coverage
guarantee.

## Plan

Grounded in 7-day ClickHouse telemetry (`v_host_gate_runs`, 2026-12-28 audit):
- **`voice-corpus`** (`grader/test_voice.py`): **310 runs**, **p50 81.9 s (88.2 s
  `azure-arm`, 102 s `azure-x64`)**, **15,081 CPU-s (4.2 CPU-h)**, **28,483
  wall-s**. `VoiceTracking.test_faked_speech_is_not_credited` calls
  `calibrate.alignment_row(("synthetic", self.stamped, {}))`, which runs **8
  time-stretches + 8 `visqol` subprocesses** (whose `row["quality"]` output the
  test never reads!) plus **20 `_alignment()` + 8 `full_band_locate()` + 4
  `concealed_opus()`** calls sequentially in one `unittest` method, alongside
  sequential codec/stretch/ViSQOL sweeps in other `VoiceTracking` methods.
- **`grader`** (`grader/test_golden.py`): **308 runs**, **p50 37.7 s (53.2 s
  `azure-x64`)**, **14,334 CPU-s (4.0 CPU-h)**. Runs ~15 sequential VMAF/ViSQOL
  calls, dual 40 s + 70 s local-vs-full-scan alignments
  (`test_long_alignment_matches_full_scan_reference`), and dual full `grade()`
  runs (`test_missing_tail_replay`) in one thread.
- **`publish`** (`publish/test_publish.py`): **200 runs**, **p50 46.3 s (74.5 s
  `azure-x64`)**, **3,301 CPU-s**. Both `FullMatrix.test_every_cell_is_required`
  (unmarked `marked=False`, `kind="published"`) and `Reports.test_both_suites`
  (marked `marked=True`, `kind="synthetic"`) generate complete synthetic A/V
  (276 cells) and Voice (561 cells) bundles sequentially in one thread, and
  `Reports.test_both_suites` runs `publish report` twice sequentially.

Settled decisions (2026-12-28, agent audit & review round 1):

- ✅ Eliminate strictly unused work (skip the 8 unread `visqol` + time-stretch
  runs in `test_faked_speech_is_not_credited`) and parallelize independent
  compute-bound cases with bounded worker pools while fixing thread-unsafe
  module-global patching (`align.FULL_SCAN_BLOCKS`) via an explicit parameter
  (rejected: weaken assertions, shrink coverage, or race on module globals
  across threads).
- ✅ Keep `FullMatrix` (`marked=False`) and `Reports.test_both_suites`
  (`marked=True`) strictly faithful to `publish/run.py:237`'s synthetic-vs-measured
  separation: optimize inside `synthetic.bundle()` / `synthetic_voice.bundle()`
  and parallelize independent suite builds/checks/renders in
  `publish/test_publish.py` rather than hardlinking one bundle across mismatched
  markings (rejected: share one marked/unmarked bundle directly, which trips
  `publish/run.py:237`).
- ✅ Keep `grader/voice-calibrate --verify` (`voice-corpus-live`) behavior 100%
  unchanged (`include_stretch=True` default on `alignment_row`).

Implementation steps:

- **Speed up `voice-corpus` (`grader/test_voice.py`, `grader/voice/calibrate.py`)**:
  - Add an optional `include_stretch: bool = True` flag to
    `grader/voice/calibrate.py:alignment_row()` (default `True` so
    `alignment_checks()` / `voice-calibrate --verify` stay identical).
  - Pass `include_stretch=False` from
    `VoiceTracking.test_faked_speech_is_not_credited` (which already tests time
    stretches in `test_time_stretch_is_heard_once` and only asserts on
    `row["losses"]` and `credit_failures`).
  - Parallelize the independent damage cases inside `alignment_row()` (or via a
    bounded `ThreadPoolExecutor` / `ProcessPoolExecutor` capped to
    `min(4, os.cpu_count() or 1)` so `voice-corpus` stays well under 1 GiB RAM
    and does not oversubscribe concurrent `quest gate` jobs) and parallelize
    independent `ffmpeg`/`visqol` sweeps in `test_voip_mode_is_heard`,
    `test_time_stretch_is_heard_once`, and `test_lossless_pcm_outscores_lossy_opus`.
- **Speed up `publish` (`publish/test_publish.py`, `publish/synthetic.py`, `publish/synthetic_voice.py`)**:
  - Profile `publish/test_publish.py` per test method (`FullMatrix`,
    `Reports.test_both_suites`, `Video`, `Voice`) and inside `synthetic.bundle()`
    / `synthetic_voice.bundle()` (JSON serialization, `verify()`/`verify_impairment()`
    rechecks, `fingerprint()` hashing, and `publish/report.py` SVG rendering).
  - Parallelize independent A/V and Voice bundle builds + checks in
    `FullMatrix.test_every_cell_is_required`, independent A/V and Voice bundle
    builds + the two determinism passes (`render("first")` and `render("again")`)
    in `Reports.test_both_suites`, and remove hot-loop overhead inside
    `synthetic.bundle()` / `synthetic_voice.bundle()` (e.g., avoiding redundant
    re-parsing/re-hashing of hardlinked shared files and caching pure
    per-profile computations) while keeping `FullMatrix` unmarked
    (`kind="published"`) and `Reports` marked (`kind="synthetic"`).
- **Speed up `grader` (`grader/test_golden.py`, `grader/voice/align.py`, `grader/audio.py`)**:
  - Add an optional `full_scan_blocks: int | None = None` parameter to
    `grader/voice/align.py:locate()` (defaulting to `FULL_SCAN_BLOCKS` at call
    time when `None` so production callers and any remaining module-level
    overrides stay intact) and pass it through `grader/audio.py:locate()`.
  - Convert both `test_long_alignment_matches_full_scan_reference` and the two
    `patch.object(align, "FULL_SCAN_BLOCKS", 0)` calls in
    `test_alignment_reacquires_after_voice_blackout_and_latency_jump`
    (`grader/test_golden.py:424`, `:436`) to pass `full_scan_blocks=...`
    explicitly so every test exercises its intended scan mode with zero
    shared-global patching.
  - Run the four independent alignment calls (40 s local, 40 s full, 70 s local,
    70 s full) in `test_long_alignment_matches_full_scan_reference` and the two
    independent `grade()` calls (`threads=None` vs `threads=1`) in
    `test_missing_tail_replay` concurrently using a bounded
    `ThreadPoolExecutor(min(4, os.cpu_count() or 1))` (with zero shared mutable
    globals), plus parallelize independent VMAF/ViSQOL subprocess subtests in
    `Golden` where subprocess execution dominates wall time.
  - Keep every existing assertion, synthetic defect, barcode test, and
    determinism invariant unchanged.
- **Validation**:
  - Time `python3 -m unittest -v grader.test_voice`,
    `python3 -m unittest -v grader.test_golden`, and
    `python3 -m unittest -v publish.test_publish` before and after on Linux,
    confirming each suite drops below ~20 s p50 on `azure-arm` / `desktop` with
    peak RSS <= 1.2 GiB and zero flaky or weakened checks.
  - Run `just check` and `just ci`.

## Hosts

- linux - FFmpeg, VMAF, ViSQOL, and libopus unit test timing and verification run on Linux

## Related

- [Narrow quest.toml cache scopes, serialize Cargo builds, and tier live suites](/quest/m3/narrow-test-cache-and-tier-live-suites.md) - complements faster unit tests with narrower cache invalidation
