# [M] Accelerate grader alignment, perceptual DSP, and A/V video pipeline toward hardware limits

## Goal

Eliminate algorithmic and I/O bottlenecks in the shared audio aligner
(`grader/voice/align.py`), perceptual DSP meters (`grader/perceptual.py`), and
A/V grading pipeline (`grader/grade.py`, `grader/video.py`,
`grader/evidence.py`, `grader/audio.py`, `grader/y4m.py`) — pushing measured
hot-path runtimes from seconds down toward hardware cache/bandwidth/core limits
while keeping every published epoch score (`AGENTS.md` Rule 6) bit-identical
or within `< 1e-12` floating-point roundoff.

## Plan

Decided 2027-01-02 (maintainer & orchestrator, `/quest-plan` grounded in host
profiling on 24-core Intel Core Ultra 7 270K Plus):

- ✅ Fix the root-cause hot-path algorithms and pipeline serialization directly
  rather than caching around slow grading or dropping rigor, verifying every
  optimization with `>= 5` alternating A/B trials via `quest gate` (`quest
  context perf`) and bit-exact / `< 1e-12` equivalence proofs against the
  current implementation (rejected: weakening alignment search coverage,
  skipping perceptual meters, or altering epoch formulas).
- ✅ Keep VMAF input strictly `yuv420p` (`1280x672` pre-cropped in Python from
  the `np.memmap` Y4M buffer) rather than `-pix_fmt gray` — verified on
  `ffmpeg-full-9.0.2` that `vf_libvmaf` rejects `AV_PIX_FMT_GRAY8` and
  auto-scales to `yuv444p` (`range:pc`), which doubles frame bytes and risks
  shifting published VMAF scores (`AGENTS.md` Rule 6).
- ✅ Keep `evidence.render()` CFR 30 fps so `hud.srt`'s per-tick `freeze_ms`
  and `latency` HUD remains frame-accurate, optimizing only buffer reuse and
  `Video` handle sharing rather than converting to VFR.

Measured baselines on 70 s A/V fixtures (`3.36M` 48 kHz samples = `26.9 MB`;
`880k` 12 kHz samples = `3.5 MB` float32; `2,100` 720p30 frames = `2.9 GB`):
- `grader/voice/align.py:locate()` takes **1.474 s** clean and **9.759 s**
  with a 20 s outage on 1 core (`_band` ×2 = **0.524 s**, `_candidates` =
  **9.347 s**, `_nodes` refinement = **0.657 s**), because every silent/lost
  10 ms step falls back to `full_peaks` (~486k 4096-pt IFFTs + 16 GB traffic).
- `grader/perceptual.py` takes **0.574 s** (`loudness` = **0.428 s** via six
  `4M`-pt FFTs including four `4M`-pt FFTs of 3-element arrays, `true_peak` =
  **0.110 s** via `3 × 96`-tap full convolution, `resample_16k` = **0.036 s**
  discarding 2/3 of outputs).

Implementation steps:

- **Audio alignment (`grader/voice/align.py`, target `< 150 ms` on 70 s outage,
  ~65× faster)**:
  - Replace full-clip out-of-cache `4M`-pt `_band()` (`align.py:92-99`) with
    L2-resident overlap-save FFT filtering (e.g., `8192` or `16384`-pt blocks),
    and cache bandpassed/unstamped reference arrays per fixture within a batch
    worker.
  - Eliminate the outage `full_peaks` collapse in `_candidates()`
    (`align.py:113-201`): short-circuit zero / below-energy-floor windows,
    batch `local_peaks` block IFFTs (`np.fft.irfft` on stacked 2D block
    arrays), pass precomputed `target_spectrum` + `target_norm` into fallback
    instead of recomputing `rfft(target, 4096)` and `np.linalg.norm(target)`,
    keep correlation in `float32`, and batch full-scan fallback targets into
    2D FFT chunks.
  - Vectorize `_nodes()` (`align.py:221-245`): precompute `cap_energy =
    np.cumsum(np.r_[0, cap**2])` once outside the loop (matching `loud`) and
    vectorize the 17-lag (`JITTER = 8`) correlation across candidate offsets
    per step instead of 100k–300k Python `np.cumsum`/`np.correlate` calls.
  - Simplify `locate()` DP (`align.py:286-316`): exploit the exact algebraic
    invariant that for all four bands `later = 1..4` (`offsets[prev] <
    offsets[current] - JITTER` with `steps[prev] <= steps[current] - 1`),
    `positions[prev] <= positions[current] - STEP + JITTER` holds
    automatically — replace those 4/5 of 2D `_DominanceMax` queries with a 1D
    segment tree over `offsets`, keeping the 2D query strictly for `later == 0`
    while preserving exact `_better()` tie-breaking and `_spliced()` semantics.
- **Perceptual DSP (`grader/perceptual.py`, target `< 15 ms` on 70 s, ~40×
  faster, ~100× less transient RAM)**:
  - Replace `loudness()`'s six `4M`-pt FFTs (`perceptual.py:99-121`) with
    either C-compiled causal `scipy.signal.sosfilt` (if adding `ps.scipy`
    strictly to `devShells.default`, never `devShells.publish`, where it
    substitutes from `cache.nixos.org`) or L2-resident pure-NumPy overlap-save
    with cached analytical `H(ω)` — benchmark both via `quest gate` and keep
    the fastest measured implementation verified `<= 1e-12` LUFS against the
    existing `loudness()`.
  - Speed up `true_peak()` (`perceptual.py:83-96`) using the exact Hölder
    block bound (`block_max >= sample_peak / ||kernel||_1`): skip blocks that
    provably cannot beat `sample_peak` before evaluating the 3× 96-tap
    polyphase convolutions (bit-identical `true_peak_dbtp`).
  - Replace `resample_16k()` (`perceptual.py:124-128`) with 3-phase polyphase
    decimation (3× fewer MACs, bit-identical). Keep `_mel()`
    (`perceptual.py:179`) in `float64` -> `complex64` so published Voice Epoch
    3 AECMOS scores remain bit-identical (`AGENTS.md` Rule 6).
- **A/V pipeline overlap & raw video pipe reduction (`grader/grade.py`,
  `grader/video.py`, `grader/evidence.py`, `grader/audio.py`, `grader/y4m.py`)**:
  - In `grader/grade.py:115-120`, overlap `audio.align()` concurrently with
    `y4m.decode()` + `video.vmaf()` (which depend only on frame IDs, not audio
    alignment), overlap `visqol` and `perceptual.score()` inside
    `grader/audio.py:239-249`, and avoid starving single-stage work with an
    unconditional `threads // 2` split (`grade.py:112`).
  - In `grader/video.py:55-79`, pre-crop the top `CROP = 48` rows (`1280x672`
    `yuv420p`) directly from `np.memmap` before piping to `ffmpeg` (removing
    both `crop` filters without introducing `auto_scale`), default `n_threads`
    to `os.cpu_count()` when `threads is None` instead of hardcoded `4`, and
    only apply neutral-UV skipping if verified bit-exact against full-chroma
    `yuv420p` in `grader/test_golden.py`.
  - In `grader/evidence.py:22-118`, accept the already-opened `reference`
    `Video` instance (avoiding a second 2,100-seek `Video()` scan) and cache
    the previous frame buffer slice when `index == prev_index` during frozen
    runs while keeping 30 fps CFR and `hud.srt` unchanged.
  - In `grader/y4m.py:93-112`, precompute `interior`/`columns` per `(width,
    height)` once instead of per frame, and avoid re-decoding all 2,100
    barcodes of the immutable `reference/video.y4m` on every cell inside a
    batch (verify once per fixture).
  - In `grader/audio.py:162-169`, replace `O(N log N)` `np.unique(ticks)` with
    a bounds-masked `O(N)` `np.bincount` (`(ticks >= 0) & (ticks < length)`),
    verified identical to the existing `np.unique` + `np.add.reduceat` output.
- **Verification & mechanical proofs**:
  - Add equivalence tests in `grader/test_oracles.py` and `grader/test_golden.py`
    proving bit-exact `align.locate()` parity (clean, latency-shifted, voiced
    splices, and 20 s outage), `<= 1e-12` `loudness()` parity, bit-exact
    `true_peak()`/`resample_16k()`/`interruptions()` parity, and VMAF score
    parity.
  - Record `>= 5` alternating A/B `quest gate` benchmark trials (median +
    range) in the PR description covering `align.locate()` (clean + 20 s
    outage), `perceptual` DSP, and end-to-end A/V `grade()`.
  - Run `just check` and `just ci`.

## Hosts

- linux - exercises full A/V and Voice gate suites and `quest gate` A/B trials on Linux

## Required

- [Verify and cut over to Voice Epoch 4](/quest/m3/verify-voice-epoch-4.md) - freezes `grader/` inputs until the rehearsed Voice Epoch 4 cutover completes

## Related

- [Lock published schemas, fix grader dispatch and validation bugs, and unify registries](/quest/m3/lock-published-schemas-and-unify-grader-registries.md) - sibling `grader/grade.py` and registry cleanup
- [Add missing grader randomized oracles and gate A/V Epoch 2 alignment fix](/quest/m4/add-grader-oracles-and-staged-alignment-fixes.md) - adds randomized `local_peaks` vs `full_peaks` and `_spliced()` oracles over `grader/voice/align.py`
- [Accelerate Voice calibration, ViSQOL batching, and ONNX core utilization](/quest/m3/accelerate-voice-calibration-and-visqol.md) - companion Voice calibration & ViSQOL hot-path optimizations
- [Decouple suite release refs and allow 1-seed non-cutover rehearsals](/quest/m9/decouple-suite-release-refs-and-fast-rehearsals.md) - full-matrix rehearsal wall time benefits directly from faster A/V and Voice grading
