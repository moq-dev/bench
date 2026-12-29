# [S] Speed up single-threaded grader, voice-corpus, and publish unit tests

## Goal

Cut p50 wall-clock time of the three slowest single-threaded PR unit test suites
(`voice-corpus`, `publish`, `grader`) by 3–5× (target <15 s each on `azure-arm`
/ `desktop`) while preserving every existing behavioral assertion, determinism
check, and coverage guarantee.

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
  calls, dual 40 s + 70 s full-scan alignments
  (`test_long_alignment_matches_full_scan_reference`), and dual full `grade()`
  runs (`test_missing_tail_replay`) in one thread.
- **`publish`** (`publish/test_publish.py`): **200 runs**, **p50 46.3 s (74.5 s
  `azure-x64`)**, **3,301 CPU-s**. Both `FullMatrix.test_every_cell_is_required`
  and `Reports.test_both_suites` independently generate complete synthetic A/V
  (276 cells + FFmpeg clips) and Voice (561 cells) bundles (**1,674 synthetic
  cells built twice per test run**) and run `publish report` twice sequentially.

Settled decisions (2026-12-28, agent audit):

- ✅ Eliminate strictly unused work (skip the 8 unread `visqol` + time-stretch
  runs in `test_faked_speech_is_not_credited`, share one read-only synthetic
  bundle across `FullMatrix` and `Reports.test_both_suites` via hardlinks) and
  parallelize independent compute-bound test cases inside each suite with a
  bounded worker pool (rejected: weaken assertions, shrink coverage, or move
  these unit suites out of PR tier).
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
    bounded `ThreadPoolExecutor` / `ProcessPoolExecutor` capped to e.g.
    `min(4, os.cpu_count() or 1)` so `voice-corpus` stays well under 1 GiB RAM
    and does not oversubscribe concurrent `quest gate` jobs) and parallelize
    independent `ffmpeg`/`visqol` sweeps in `test_voip_mode_is_heard`,
    `test_time_stretch_is_heard_once`, and `test_lossless_pcm_outscores_lossy_opus`.
- **Speed up `publish` (`publish/test_publish.py`)**:
  - Build one module-scoped read-only synthetic A/V bundle and one Voice bundle
    in `setUpModule()` (cleaned up via `addModuleCleanup`), and have
    `FullMatrix.test_every_cell_is_required` and `Reports.test_both_suites` copy
    from it via hardlinks (`shutil.copytree(..., copy_function=os.link)`—already
    used in `Cases.copy()`), cutting synthetic bundle generation in half without
    sharing mutable state.
  - Ensure `synthetic.clip` and `synthetic_voice.conversation` caches stay warm
    within the process and verify `Reports.test_both_suites` still checks
    byte-for-byte deterministic repeat rendering (`render("first") ==
    render("again")`).
- **Speed up `grader` (`grader/test_golden.py`)**:
  - Run independent `test_long_alignment_matches_full_scan_reference` cases
    (40 s and 70 s, local vs. full-scan) concurrently using a bounded
    `ThreadPoolExecutor(min(4, os.cpu_count() or 1))` (NumPy FFT/correlation
    releases the GIL) and run the independent `grade(..., threads=None)` vs
    `grade(..., threads=1)` calls in `test_missing_tail_replay` concurrently,
    plus pre-compute or parallelize independent VMAF/ViSQOL fixture checks where
    subprocess execution dominates wall time.
  - Keep every existing assertion, synthetic defect, barcode test, and
    determinism invariant unchanged.
- **Validation**:
  - Time `python3 -m unittest -v grader.test_voice`,
    `python3 -m unittest -v grader.test_golden`, and
    `python3 -m unittest -v publish.test_publish` before and after on Linux,
    confirming 3–5× wall-time reduction and peak RSS <= 1.2 GiB.
  - Run `just check` and `just ci`.

## Hosts

- linux - FFmpeg, VMAF, ViSQOL, and libopus unit test timing and verification run on Linux

## Related

- [Narrow quest.toml cache scopes, align live test tiers, and drop duplicate Cargo release builds](/quest/m3/narrow-test-cache-and-tier-live-suites.md) - complements faster unit tests with narrower cache invalidation
