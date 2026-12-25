# [M] Fix A/V freeze threshold, audio PLC/ViSQOL alignment, lip-sync tails, effective FPS, and 180p barcode

## Goal

Eliminate silent A/V grading distortions in `grader/` before epoch 1 locks:
separate true video stalls from sub-freeze cadence jitter, stop crediting NetEq
packet-loss concealment as received speech, remove mid-span ViSQOL clicks, close
the negative lip-sync tail blind spot, cap `effective_fps` against queue-drain
inflation, and harden the 36-row barcode so high-QP 180p frames remain readable.

## Plan

Decided 2026-12-25 (maintainer, `/quest-plan`):

- ✅ Redefine `video.freeze_pct` and `video.max_freeze_ms` in `grader/video.py`
  using the W3C WebRTC true-stall threshold (`>= max(3 * FRAME_MS, FRAME_MS + 150 ms)`
  = 183.33 ms for 30 fps) and report sub-freeze frame-pacing irregularity
  separately as `video.cadence_jitter_ms`, keeping LiveKit's shipped 20 fps
  lower rungs unchanged (rejected: add 1-refresh tolerance and override LiveKit
  to 30 fps; keep the zero-tolerance formula with disclosure only).
- ✅ Consolidate A/V audio alignment (`grader/audio.py`) onto Voice's stricter
  `grader/voice/align.py` (300–5,000 Hz bandpass + pitch-period splice check)
  to close Chromium NetEq's 32–41% PLC false credit on `lossy-wifi`, fix
  `visqol()` mid-span reference cutting (`grader/audio.py`), add
  `av_sync.lip_sync_ms.p05` and `av_sync.lip_sync_ms.abs_p95` with linear
  interpolation of `audio_latency` (`grader/video.py`), fix `effective_fps`
  to use the fixed scored duration denominator, and harden the 36-row optical
  barcode in `grader/y4m.py` within `STRIP = 36, CROP = 48` while emitting
  `video.unreadable_frames` in `report.json` (delegated maintainer decision;
  keeping the pinned Sintel corpus for epoch 1).

Implementation steps:

1. **True video stall threshold and cadence jitter (`grader/video.py`)**:
   - Define `FREEZE_THRESHOLD_MS = max(3 * FRAME_MS, FRAME_MS + 150.0)`
     (183.33 ms at 30 fps) and count a held interval toward `video.freeze_pct`
     and `video.max_freeze_ms` only when the inter-fresh-frame gap reaches or
     exceeds `FREEZE_THRESHOLD_MS` (recording the full stall duration beyond
     `FRAME_MS` or per the W3C stall rule consistently across fresh-frame gaps
     and missing prefixes/tails; document the exact formula in
     `grader/README.md` and `publish/catalog.json`).
   - Compute `video.cadence_jitter_ms` (e.g., p95 absolute deviation of
     consecutive fresh-frame presentation intervals from the expected source
     step `(frame_b - frame_a) * FRAME_MS`, or `0.0` when all fresh intervals
     are exact, `None` when fewer than two fresh frames arrive) so 20 fps
     lower rungs and rAF jitter stay visible without inflating `freeze_pct`.
   - Fix `video.effective_fps` (`grader/video.py:144`) to divide `len(pairs)`
     by the fixed scored window duration (`duration_s = (len(reference) - warmup) / FPS`,
     never `last_change - first_change`) so buffered queue drains can never
     report > 30 fps.

2. **Symmetric lip-sync tails and interpolated audio pairing (`grader/video.py`, `grader/report.py`)**:
   - Replace `audio_latency[round(frame * FRAME_MS / 10)]` in `grader/video.py`
     with linear interpolation between the bracketing 10 ms audio steps (falling
     back to the sole available neighbor only when the fractional position is
     within half a step, or `None` when neither neighbor matched), removing up
     to ±5 ms quantization bias on `av_sync.lip_sync_ms`.
   - Extend `av_sync.lip_sync_ms` in `grader/video.py` / `grader/report.py`
     to emit `p05` (catching negative video-behind-audio tails) and `abs_p95`
     (95th percentile of `|audio - video|` magnitude) alongside `p50` and `p95`
     (and `p99` if already landed on `main`).

3. **Unify A/V audio alignment onto `grader/voice/align.py` and fix `visqol()` (`grader/audio.py`)**:
   - Replace `grader/audio.py:locate()`'s raw broadband 100 ms correlation with
     the shared bandpass + 40 ms anchor + pitch-period splice detector from
     `grader/voice/align.py` (moving the shared core into `grader/audio.py` or
     a shared module used by both A/V and Voice without duplicating logic) so
     synthesized PLC waveforms are rejected consistently across both suites.
   - Fix `grader/audio.py:visqol()` so when a matched span's reference and
     captured lengths differ by a few samples (due to codec boundary shift or
     a single removed pitch period), boundaries are trimmed cleanly instead of
     slicing `ref.wav` at `half = (end - start) // 2` and injecting an
     artificial click at the midpoint of every span.

4. **Harden 36-row optical barcode and surface `video.unreadable_frames` (`grader/y4m.py`, `grader/video.py`)**:
   - Within the existing `STRIP = 36, CROP = 48` luma budget (so VMAF crop
     geometry stays identical), redesign the barcode layout to use wider
     horizontal cells stacked across rows (e.g., 2–3 stacked bands inside the
     36 rows so each bit spans >= 8×12 luma pixels at 1280×720, surviving 4×
     downscale to 320×180 and high-QP H.264 quantization) with stronger
     error-correction/redundancy and majority voting across repeated copies.
   - Emit `video.unreadable_frames` (count of scored captured frames whose
     barcode failed decode) in `report.json` (`grader/video.py`,
     `grader/report.py`, `runner/bundle.py`, `publish/catalog.json`,
     `publish/run.py`, `site/src/lib/views.ts`) so barcode corruption is never
     silent.

5. **Bump A/V schema and update downstream consumers**:
   - Bump `grader/report.py` `SCHEMA_VERSION` by +1 over `main` (keeping prior
     versions in `SUPPORTED_SCHEMA_VERSIONS`), updating `runner/bundle.py`,
     `publish/catalog.json`, `publish/run.py`, `publish/synthetic.py`,
     `site/src/lib/data.ts`, `site/src/lib/views.ts`, `site/src/lib/readout.ts`,
     and `grader/README.md`.
   - Add unit tests in `grader/test_golden.py` (verifying true-stall vs
     20 fps cadence jitter, fixed-duration `effective_fps` under burst drain,
     negative lip-sync `p05`/`abs_p95` and linear interpolation, NetEq-style
     PLC rejection, `visqol()` boundary trimming without midpoint clicks, and
     180p high-QP H.264 round-trip decode of the hardened barcode plus
     `unreadable_frames` reporting), `publish/test_publish.py`, and
     `site/test/`.
   - Run `just check` and `just ci`.

## Hosts

- linux - grader ffmpeg, ViSQOL, and VMAF tests run on Linux

## Related

- [Publish the first A/V run and launch bench.moq.dev](/quest/m1/site-and-schedule.md) - gated on these epoch-1 grader fixes
- [Add p99 latency, post-step recovery metrics, and A/V link-rate series](/quest/m0/p99-recovery-and-link-series.md) - parallel A/V schema update; whichever lands second bumps `SCHEMA_VERSION` +1 over `main`
- [Add zero-human perceptual audio, artifact, and AECMOS-48k graders](/quest/m0/perceptual-audio-and-aecmos-graders.md) - parallel A/V schema update sharing `grader/audio.py` pilot-cancellation and schema bump coordination
- [Fix Voice null-EoT on dropped endings, in-band WebRTC signaling, and adapter timing/contract parity](/quest/m0/bias-voice-timing-signaling-and-eot.md) - coordinates `unbroken()` jitter/loss behavior in the shared audio aligner
- [Plot real per-seed trade-off points, coverage annotations, and partial-outage markers](/quest/m1/bias-honest-tradeoff-charts.md) - consumes updated A/V freeze and coverage metrics
