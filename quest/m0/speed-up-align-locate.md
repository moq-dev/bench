# [S] Speed up A/V audio alignment in grader/voice/align.py

## Goal

Eliminate the quadratic runtime scaling in `grader/voice/align.py`
(`_candidates()` and `locate()`) so 70 s A/V clip grading drops from ~59 s back
near ~12 s (and 40 s clips from ~19 s back near ~4–5 s) while preserving Voice
calibration and A/V alignment accuracy with no `SCHEMA_VERSION` or epoch
change.

## Plan

Decided 2026-12-26 (maintainer, `/quest-import`):

- ✅ Plan an `[S]` non-blocking quest (queued after
  [moq-dev/bench#199](https://github.com/moq-dev/bench/pull/199)) allowing an
  exact sub-quadratic DP speedup in `locate()` plus banded/causal local-window
  candidate search with full-clip fallback in `_candidates()`, verified to
  preserve Voice calibration and A/V match parity (rejected: require strict
  bit-for-bit identity on arbitrary non-causal synthetic inputs at the cost of
  a smaller speedup; close #205 and accept ~59 s grading per 70 s clip).

Root cause (verified in `grader/voice/align.py`):

- [moq-dev/bench#199](https://github.com/moq-dev/bench/pull/199) routes A/V
  `grader/audio.py:locate()` through `grader/voice/align.py:locate()` so A/V
  gets Voice's 300–5,000 Hz bandpass + pitch-period splice detector.
- `grader/voice/align.py` was written for 6–8 s Voice clips (~600–800 steps)
  and contains two `O(T^2)` loops that dominate on 40–70 s A/V clips
  (4,000–7,000 steps, ~900k 12 kHz samples):
  1. `_candidates()` (`grader/voice/align.py:60-65`) correlates every 10 ms
     anchor against all ~220 overlap-save FFT blocks of the full capture
     (~1.5M 4096-point IFFTs and 28,000 full-length `argmax` scans on a 70 s
     clip).
  2. `locate()` (`grader/voice/align.py:151-158`) scans `offsets[:first]`,
     `positions[:first]`, and `totals[:first]` for every node in Python
     (`O(N^2)`).

Implementation steps:

1. **Profile first on real 40 s and 70 s A/V clips plus Voice corpus clips**:
   - Measure wall-clock time split across `_band`, `_candidates`, `_nodes`,
     `locate` DP, and `_spliced` before editing so every optimization targets a
     measured hotspot.

2. **Replace the `O(N^2)` DP in `grader/voice/align.py:143-162` with an exact
   sub-quadratic DP**:
   - Exploit that `later = clip(ceil((offsets[node] - offsets[:first] - JITTER)
     / audio.STEP), 0, ANCHOR // audio.STEP)` only takes 5 discrete integer
     values (`0..4`, since `ANCHOR // audio.STEP == 4`).
   - Maintain exact prefix maxima per `(position, offset)` dominance region
     (e.g., coordinate-compressed Fenwick tree / segment tree or exact
     5-bucket frontier) so `locate()` computes the identical optimal score and
     backpointers in `O(N log N)`–`O(N log^2 N)` time.

3. **Make `_candidates()` (`grader/voice/align.py:45-81`) near-linear `O(T)`
   with full-clip fallback**:
   - Keep full-clip correlation directly when the capture is short (e.g., Voice
     clips spanning only a handful of FFT blocks).
   - On longer captures, track active candidate offsets across anchors and
     correlate each anchor only against the overlapping FFT blocks covering a
     generous local/causal search window around those tracked offsets — **and
     fall back to full-clip correlation** whenever an anchor has no local peak
     `>= 0.5`, its best local peak is weak or disagrees with neighboring
     anchors (so self-similar voiced speech in the old window cannot mask a
     multi-second jump), or on periodic full-clip probe anchors (e.g., every
     few seconds) to re-acquire after large jumps, long blackouts, or initial
     clock offsets.
   - Evaluate `float32` / `complex64` FFTs or batched target transforms where
     profiling shows further gain without shifting correlation peaks.

4. **Verify parity, fallback correctness, and performance (`AGENTS.md` Rule 6)**:
   - Keep `grader/audio.py:visqol()` (pinned by
     `grader/test_voice.py:test_shared_playout_is_used_once`) and Voice
     calibration limits completely unchanged.
   - Add tests in `grader/test_voice.py` and `grader/test_golden.py` verifying:
     - exact equivalence of the sub-quadratic DP against a reference quadratic
       implementation on randomized node graphs,
     - full-clip fallback recovery across a sudden multi-second latency jump
       landing inside voiced speech (where self-similar voicing can score
       `0.5–0.6` in the old window) and across a long blackout,
     - match parity against the previous `align.locate()` across Voice corpus
       fixtures and 40 s / 70 s A/V fixtures (investigate and tighten fallback
       if any corpus clip's match set diverges, rather than accepting silent
       formula drift).
   - Record before/after grading times on 40 s and 70 s A/V clips in PR
     `## Validation`.
   - Run `just check` and `just ci`.

## Hosts

- linux - grader ffmpeg, ViSQOL, and VMAF tests run on Linux

## Required

- [Fix A/V freeze threshold, audio PLC alignment, lip-sync tails, effective FPS, and 180p barcode](/quest/m0/bias-av-grader-and-barcode.md) - routes A/V `grader/audio.py:locate()` through `grader/voice/align.py:locate()`

## Related

- [Publish the first A/V run and launch bench.moq.dev](/quest/m1/site-and-schedule.md) - non-blocking; cuts full-matrix A/V grading time when landed before a run
- [moq-dev/bench#199](https://github.com/moq-dev/bench/pull/199) - switched A/V audio alignment to `grader/voice/align.py:locate` and reported the 12 s to 59 s slowdown

## Closes

- [moq-dev/bench#205](https://github.com/moq-dev/bench/issues/205)
