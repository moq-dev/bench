# [S] Accelerate Voice calibration, ViSQOL batching, and ONNX core utilization

## Goal

Make `just voice-verify` (`grader/voice-calibrate --verify --all-epochs`) and
Voice ViSQOL/scoring loops intrinsically fast and core-efficient — eliminating
~160 serial/duplicate `ffmpeg` transcodes, 3-subprocess ViSQOL overhead,
25× `pkg-config`/`CDLL(libopus)` reloads, pure-Python `time_stretch()` loops,
serial verification phases, and idle cores under RAM-capped ASR workers —
reducing `voice-corpus-live` and `just voice-verify` cost at the root so
nightly, release-gate, and on-demand calibration runs stay fast and core-efficient
without weakening any calibration gate (`AGENTS.md` Rules 4–6).

## Plan

Decided 2027-01-02 (maintainer & orchestrator, `/quest-plan` codebase audit):

- ✅ Fix the underlying subprocess churn, serialization, and Python inner loops
  in `grader/voice/calibrate.py`, `grader/audio.py`, `grader/voice/score.py`,
  and `grader/voice/model.py` alongside async tiering in
  `/quest/m3/tier-heavy-live-matrices-and-calibration-async.md` (rejected:
  leaving ~160 serial `ffmpeg` transcodes and 48 serial SVR model loads
  unfixed in nightly/release-gate and local `just voice-verify` runs).
- ✅ Keep `aresample=16000:resampler=soxr` intact for every ViSQOL comparison
  (never substituting `resample_16k`'s 25-tap Hamming filter) so published
  ViSQOL MOS scores remain 100% bit-exact (`AGENTS.md` Rule 6).
- ✅ Keep production `score_uplink()` defaulting to `perceptual=True` with no
  skip flag on `grader/voice/grade`; only `calibrate.py`'s internal
  `pilot_checks()` avoids computing and discarding unused DNSMOS/DSP meters.

Implementation steps:

- **Eliminate `ffmpeg` / `visqol` subprocess churn (`grader/audio.py`,
  `grader/voice/calibrate.py`)**:
  - In `grader/audio.py:191-214`, replace the 2 sequential `ffmpeg` resample
    spawns inside `visqol(..., speech=True)` with a single dual-input /
    dual-output `ffmpeg` invocation (`aresample=16000:resampler=soxr` on both
    streams), cutting 2× process spawn overhead with bit-identical PCM output.
  - Add a batch ViSQOL helper using `visqol --batch_input_csv` (verified
    bit-identical against per-pair `visqol` invocations on the pinned corpus)
    so `calibrate.py`'s 48 `alignment_checks` load the ViSQOL SVR model **once**
    instead of 48 times.
  - Memoize `(asset, codec, kbps)` transcodes across `captures()`,
    `pilot_round_trip_checks()`, and `alignment_row()` in
    `grader/voice/calibrate.py:191,355,446-453` (eliminating 32+ duplicate
    `REPLIES` encodes) and run all distinct `ffmpeg` transcodes concurrently in
    a `ThreadPoolExecutor` across `os.cpu_count()`.
- **Eliminate Python inner-loop & `libopus` reload bottlenecks
  (`grader/voice/calibrate.py`, `grader/voice/score.py`, `grader/audio.py`)**:
  - Cache the `libopus` `ctypes.CDLL` handle once per process instead of
    running `pkg-config` + `CDLL` 25× inside `concealed_opus()`
    (`calibrate.py:97-98`).
  - Vectorize `time_stretch()`'s 151-lag correlation search
    (`calibrate.py:131-155`) with strided/batched NumPy dot products instead of
    ~75k Python generator iterations per clip across 48 clips.
  - Replace `grader/voice/score.py:127`'s 480-tap `np.convolve` moving average
    in `_activity()` with `O(N)` `cumsum` (verified exact against the existing
    box filter), reuse resampled 16 kHz uplink audio between ASR and DNSMOS in
    `score_uplink()` when playout matches (`voice/score.py:201,268`), and cache
    immutable reference `pilot()` arrays (`audio.py:63-79`) instead of
    regenerating them 2–4× per capture.
- **Unblock calibration & ASR core utilization (`grader/voice/calibrate.py`,
  `grader/voice/model.py`, `grader/voice/score.py`)**:
  - Flatten `alignment_checks()` (`calibrate.py:346-369`) across all `(asset,
    condition)` pairs up to `os.cpu_count()` (no ASR models are loaded there,
    so `GRADE_JOBS = 6` needlessly starves 24-core hosts).
  - Avoid computing and discarding DNSMOS, `true_peak`, and `loudness` in
    `pilot_checks()` (`calibrate.py:162-183`), which only checks `clean`,
    `latency_ms`, and `audio_coverage_pct`.
  - Overlap independent non-ASR calibration phases (`perceptual_checks`,
    `pilot_checks`, `rejection_checks`, `alignment_checks`) and scale ASR
    worker count dynamically to `min(available_ram // 2GB, cores)` instead of
    a hardcoded `GRADE_JOBS = 6`.
  - Allow `grader/voice/model.py:66-82` (`_recognizer`) and
    `grader/perceptual.py:39-46` (`_session`) to accept an explicit thread
    budget when `workers < physical_cores`, gated on an explicit **bit-exact
    transcript + token-timestamp parity test** across the pinned Voice corpus
    so multi-threaded ONNX Runtime never introduces nondeterministic token
    drift (`AGENTS.md` Rule 5).
- **Verification**:
  - Verify bit-exact parity for single-ffmpeg `visqol`, `--batch_input_csv`,
    `_activity()`, `time_stretch()`, and (if enabled) `num_threads > 1` ASR.
  - Record `>= 5` alternating A/B `quest gate` wall-clock trials (median +
    range) of `grader/voice-calibrate --verify --all-epochs` in the PR
    description.
  - Run `just check` and `just ci`.

## Hosts

- linux - runs `voice-corpus-live` (`grader/voice-calibrate --verify --all-epochs`) and `quest gate` A/B trials on Linux

## Required

- [Verify and cut over to Voice Epoch 4](/quest/m3/verify-voice-epoch-4.md) - freezes Voice calibration and grader inputs until the rehearsed Voice Epoch 4 cutover completes

## Related

- [Accelerate grader alignment, perceptual DSP, and A/V video pipeline toward hardware limits](/quest/m3/accelerate-grader-alignment-dsp-and-video-pipeline.md) - companion `align.py` and `perceptual.py` speedups shared with `calibrate.py`
- [Move heavy multi-scenario live netem matrices to async nightly and release-gate tiers](/quest/m3/tier-heavy-live-matrices-and-calibration-async.md) - tiers `voice-corpus-live` into async `nightly` / `release-gate` while this quest cuts its root-cause runtime
