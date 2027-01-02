# [S] Move slow PR grader proofs async and cut wasted perceptual subprocesses

## Goal

Cut PR-tier `[tests.grader]` wall time from ~62.6 s (p50 88–111 s in 7-day
telemetry, 0/27 failures in 3 days) down to `< 10 s` and cut
`publish/test_publish.py`'s `FullMatrix` re-verification overhead (~11.5 s)
without weakening any perceptual score assertion, alignment equivalence proof,
or matrix-completeness check — moving the 36.3 s 40 s / 70 s brute-force
full-scan alignment proof to `tier = "nightly"` / `release-gate`, cutting
~15–20 unused `ffmpeg`/`libvmaf`/`visqol` subprocess spawns in `Golden` tests
that never inspect perceptual scores, and eliminating redundant full-matrix
re-hashing loops in `FullMatrix`.

## Plan

Decided 2027-01-02 (maintainer & orchestrator, `/quest-plan` for Vision update
`kixel-ai/quest#3220` grounded in ClickHouse telemetry and method-level
profiling):

- ✅ Move `LongAlignment.test_long_alignment_matches_full_scan_reference`
  (`grader/test_golden.py:931-937`, **36.33 s / 58%** of `grader.test_golden`)
  out of `tier = "pr"` into a dedicated `tier = "nightly"` task
  (`grader-long-alignment`, automatically included in `release-gate` /
  `just ci-release` and Sun–Thu `bench.yml` `nightly-tests`) rather than
  deleting the proof or keeping a 36 s brute-force `full_scan_blocks=10**9`
  reference blocking every `just check` run (rejected: dropping the equivalence
  proof; keeping a 36 s brute-force scan in PR tier).
- ✅ Keep real `ffmpeg`/`libvmaf` and `visqol` end-to-end assertions intact in
  every `Golden` test that actually verifies perceptual scores
  (`test_lag_and_scaled_h264`, `test_every_other_frame_and_variable_sync`,
  `test_warmup_ramp_passes_clean`, `test_silent_gap`,
  `test_full_band_distortion_and_clock_step`), and bypass unused `libvmaf` /
  `visqol` subprocess spawns only in timeline/freeze/sync/coverage/alignment
  tests whose perceptual return values are discarded.
- ✅ Keep full-matrix A/V + Voice bundle verification intact in
  `publish/test_publish.py` (`FullMatrix.test_every_cell_is_required`, 11.51 s),
  verifying the complete unmarked matrix once and checking missing-seed refusal
  per row without serially re-hashing all 837 seeds 15+ times.

Implementation steps:

- **Move `LongAlignment` to `tier = "nightly"` (`grader/test_golden.py`,
  `grader/test_long_alignment.py`, `quest.toml`, `test_cache.py`)**:
  - Extract `dropouts`, `alignment_case`, and `LongAlignment` from
    `grader/test_golden.py` into `grader/test_long_alignment.py`.
  - Add `[tests.grader-long-alignment]` with `tier = "nightly"` in `quest.toml`
    scoped strictly to audio alignment and `grader/test_long_alignment.py`
    (verified by `test_cache.py`), so it runs nightly in `bench.yml` and before
    release promotion in `just ci-release` rather than on every `just check`.
- **Cut wasted `libvmaf` / `visqol` subprocesses in `grader/test_golden.py`**:
  - In `Golden.picture()`, `Golden.pictures()`, and `sound()`, allow callers
    that test timeline/freeze/cadence/sync/coverage/alignment (and never inspect
    `v["vmaf"]` or `a["visqol_mos"]`) to patch `video.vmaf` / `audio.visqol`
    with deterministic stubs — specifically across `test_stall_across_warmup`,
    `test_warmup_stall_and_outages`, `test_audio_after_warmup`,
    `test_missing_packet_and_concealment`, `test_catch_up_and_postroll`,
    `test_repeated_opus`, `test_loop_after_missing_tail`,
    `test_cadence_and_stall_boundary`, `test_queue_drain`,
    `test_sync_interpolates_only_matched_neighbors`, `test_one_second_hold`,
    and `test_lost_start_and_tail` (eliminating ~15–20 wasted `ffmpeg` /
    `visqol` subprocesses per run).
  - Keep real `libvmaf` and `visqol` execution untouched in
    `test_warmup_ramp_passes_clean`, `test_upscaled_layer_fails_clean`,
    `test_late_720p_fails_clean`, `test_lag_and_scaled_h264`,
    `test_every_other_frame_and_variable_sync`, `test_silent_gap`,
    `test_full_band_distortion_and_clock_step`, and
    `test_video_latency_step_and_barcode_mask`.
- **Cut redundant full-matrix re-hashing in `publish/test_publish.py`**:
  - In `FullMatrix.test_every_cell_is_required` (`publish/test_publish.py:153-193`),
    keep the full A/V + Voice bundle build and single `suite.check(root)`
    assertion verifying exact cell count, file hash count, and `describe()`
    matrix coverage.
  - Avoid repeating `suite.check(root)` (which re-hashes all 837 seeds across
    disk) sequentially for every hidden-row case: either verify missing-seed
    refusal in parallel / on a patched per-row matrix slice or fail fast in
    `suite.check()` before hashing when a required seed directory is missing
    (check `index.json` + required cell/seed existence before hashing every
    other seed's files!).
- **Verification**:
  - Measure before/after wall time of `python3 -m unittest -v grader.test_golden`
    and `python3 -m unittest -v publish.test_publish` via `quest gate`, plus
    `quest test --only grader-long-alignment`.
  - Run `just check` and `just ci`.

## Hosts

- linux - verifies PR grader/publish timings and nightly `grader-long-alignment` task

## Required

- [Verify and cut over to Voice Epoch 4](/quest/m3/verify-voice-epoch-4.md) - freezes `grader/`, `publish/`, and `quest.toml` until the rehearsed Epoch 4 cutover completes
- [Add the nightly and release test lanes](/quest/m3/add-nightly-and-release-test-lanes.md) - runs `LongAlignment` nightly and before every release once it leaves `pr`

## Related

- [Move heavy multi-scenario live netem matrices to async nightly and release-gate tiers](/quest/m3/tier-heavy-live-matrices-and-calibration-async.md) - tiers the live adapter suites the same way
- [Accelerate grader alignment, perceptual DSP, and A/V video pipeline toward hardware limits](/quest/m3/accelerate-grader-alignment-dsp-and-video-pipeline.md) - accelerates `align.locate()` and `video.vmaf()` at the root (shrinking `grader-long-alignment` nightly runtime too)
- [Accelerate publish bundle, synthetic fixtures, publisher I/O, and site PR tests toward hardware limits](/quest/m3/accelerate-publish-bundle-synthetic-and-site-tests.md) - accelerates `publish synthetic` and `publish.test_publish` at the root
- [Decouple A/V and Voice cache scopes and eliminate redundant pre-push runs](/quest/m3/decouple-suite-cache-scopes-and-drop-all-from-ci.md) - decouples `quest.toml` task scopes
