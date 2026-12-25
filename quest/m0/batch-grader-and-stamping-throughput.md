# [M] Speed up batch grading and single-pass A/V stamping

## Goal

Cut full-run A/V and Voice grading time 2x–3x and eliminate >1 TB of VMAF temp
SSD writes by piping VMAF frames, capping per-grader FFmpeg/VMAF threads in
`batch.py`, decoupling Voice batch capture count from worker count with cached
Parakeet ONNX workers, and stamping A/V durations in one pass — while preserving
bit-identical scored reports and timelines (`report.json`, `transcript.json`,
`timeline.jsonl`, `voice-timeline.jsonl`).

## Plan

Settled 2026-12-25 (maintainer, `/quest-plan`):

- ✅ Decouple `batch_captures` from `grader_workers` in `runner/batch.py` (up to
  64 Voice captures per batch graded across `physical_cores` persistent
  `--batch` workers reusing one cached Parakeet `OfflineRecognizer`) alongside
  A/V piped VMAF, per-grader thread caps, and single-pass stamping (rejected:
  keep `batch_captures == physical_cores` and skip Voice matrix ONNX worker
  reuse).

Implementation steps:

1. **A/V piped VMAF, thread caps, and overlapped render**:
   - In `grader/video.py`, stream `cap` and `ref` into `ffmpeg` via two named
     FIFOs or `pass_fds` pipes instead of writing `temp/cap` and `temp/ref` to
     disk, and lower `DISK_BYTES` in `runner/batch.py` to match the reduced
     per-capture footprint while retaining headroom for raw Y4M/WAV and temp
     audio files.
   - Add a `--threads` option to `grader/grade` / `grader/grade.py` so
     `batch.py` passes `--threads 1` when running `physical_cores` graders in
     parallel, propagating it to `libvmaf=...:n_threads=<n>` (`grader/video.py`)
     and `libx264 -threads <n>` (`grader/evidence.py`) while keeping standalone
     `grader/grade` defaults fast (`libx264` bitstream bytes depend on thread
     count, so `comparison.mp4` hashes will differ from multi-threaded encodes
     while remaining reproducible for a given `--threads`).
   - In `grader/grade.py`, separate barcode decoding (`rows`) from `vmaf()` so
     `vmaf()`, `render()`, and `audio.score()` overlap in the
     `ThreadPoolExecutor`.
2. **Voice cached ONNX recognizer and decoupled batching**:
   - Memoize `sherpa_onnx.OfflineRecognizer.from_transducer` by `model_dir` via
     `@functools.cache` in `grader/voice/model.py` (preserving single-threaded
     `OMP_NUM_THREADS=1`, `MKL_NUM_THREADS=1`, `num_threads=1` determinism).
   - Add `--batch <manifest.json>` support to `grader/voice/grade` /
     `grader/voice/score.py` so one `unshare`-isolated worker grades a chunk of
     `(reference, capture, output)` triples sequentially in one process, while
     preserving the single-capture CLI and overlapping `score_uplink` +
     `score_downlink` in single-capture mode.
   - In `runner/batch.py`, decouple `workers` (`physical_cores`, memory-bounded)
     from `batch_captures` (suite-specific per-capture disk estimate: A/V stays
     disk-bounded near `workers`, while Voice captures take ~3 MB each so up to
     64 captures accumulate per batch before `workers` persistent `--batch`
     processes grade them in parallel and exit before the next capture batch).
     Clean captures still batch and gate before the first impaired capture.
   - Update `grader/voice/calibrate.py` (`--verify`) to reuse `--batch` workers
     across its corpus checks instead of spawning one cold ONNX subprocess per
     capture.
3. **Single-pass A/V stamping**:
   - In `grader/stamp.py` and `runner/__main__.py`, stamp all required A/V
     durations (`40, 60, 65, 70` s) in a single FFmpeg decode pass (teeing or
     prefix-slicing from the longest duration), verifying identical Y4M frames
     and WAV samples.
4. **Verify**:
   - Prove bit-identical `report.json`, `transcript.json`, `timeline.jsonl`, and
     `voice-timeline.jsonl` outputs before and after via `grader/test_golden.py`,
     `grader/test_voice.py`, `runner/test_batch.py`, `just voice-verify`
     (checking `evidence_differences == []`), and `just ci`, and verify
     `comparison.mp4` remains valid, playable, and frame-count-identical under
     `--threads 1`.

## Hosts

- linux - batch isolation (`unshare`), VMAF, and ViSQOL tests run on Linux
