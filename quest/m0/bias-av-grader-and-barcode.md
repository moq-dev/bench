# [M] Fix A/V freeze threshold, audio PLC alignment, lip-sync tails, effective FPS, and 180p barcode

## Goal

Eliminate silent A/V grading distortions in `grader/` before epoch 1 locks
without altering any Voice grading formula: separate true video stalls from
sub-freeze cadence jitter, stop crediting NetEq packet-loss concealment as
received A/V speech, close the negative lip-sync tail blind spot, clamp
`effective_fps` against queue-drain inflation, and harden the 36-row barcode so
high-QP 180p frames remain readable.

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
  to close Chromium NetEq's 32–41% PLC false credit on `lossy-wifi` while
  leaving `grader/audio.py:visqol()` (pinned by commit `f3576f4` and
  `test_shared_playout_is_used_once`) and Voice grading outputs unchanged; add
  `av_sync.lip_sync_ms.p05` and `av_sync.lip_sync_ms.abs_p95` with linear
  interpolation of `audio_latency` (`grader/video.py`), clamp `effective_fps`'s
  playout-window denominator at the scored duration so queue drains cannot
  exceed 30 fps while growing delay still lowers `effective_fps`, and harden
  the 36-row optical barcode in `grader/y4m.py` within `STRIP = 36, CROP = 48`
  while emitting `video.unreadable_frames` in `report.json` (delegated
  maintainer decision; keeping the pinned Sintel corpus for epoch 1).

Implementation steps:

1. **True video stall threshold and cadence jitter (`grader/video.py`)**:
   - Define `FREEZE_THRESHOLD_MS = max(3 * FRAME_MS, FRAME_MS + 150.0)`
     (183.33 ms at 30 fps) and count a held interval toward `video.freeze_pct`
     and `video.max_freeze_ms` only when the inter-fresh-frame gap reaches or
     exceeds `FREEZE_THRESHOLD_MS` (recording the full stall duration beyond
     `FRAME_MS` or per the W3C stall rule consistently across fresh-frame gaps
     and missing prefixes/tails; document the exact formula in
     `grader/README.md` and `publish/catalog.json`).
   - Compute `video.cadence_jitter_ms` as the 95th-percentile absolute
     deviation of consecutive scored fresh-frame presentation intervals from
     **one source frame interval `FRAME_MS`** (`|(capture_b - capture_a) - FRAME_MS|`,
     `0.0` for smooth 30 fps playback and `None` when fewer than two fresh
     frames arrive) so both LiveKit's 20 fps lower rungs (`33.33 ms`) and
     sub-freeze frame skips (`< 183.33 ms`) stay clearly visible without
     inflating `freeze_pct`.
   - Fix `video.effective_fps` (`grader/video.py:144`) to keep the playout
     window `elapsed = playout_end - playout_start` while clamping its lower
     bound at the scored duration:
     `1000 * len(pairs) / max(elapsed, (len(reference) - warmup) * FRAME_MS)`.
     Growing delay across the clip still lowers `effective_fps` below
     `0.3 * frames_received_pct`, while a queue drain shrinking `elapsed` can
     never inflate `effective_fps` above 30 fps.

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

3. **Reuse `grader/voice/align.py` for A/V audio alignment without altering Voice grading (`grader/audio.py`)**:
   - Replace A/V's raw broadband 100 ms correlation in `grader/audio.py:locate()`
     by calling `grader/voice/align.py:locate()` (the 300–5,000 Hz bandpass +
     40 ms anchor + pitch-period splice detector) so synthesized NetEq PLC
     waveforms are rejected in A/V just as they are in Voice.
   - Leave `grader/voice/align.py`'s Voice behavior and `grader/audio.py:visqol()`
     (including commit `f3576f4`'s single pitch-period cut pinned by
     `grader/test_voice.py:test_shared_playout_is_used_once`) completely
     unchanged so Voice grading results remain byte-for-byte identical.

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
     20 fps `cadence_jitter_ms` = `33.33 ms`, clamped-playout `effective_fps`
     under both queue drain and growing delay, negative lip-sync
     `p05`/`abs_p95` and linear interpolation, NetEq-style PLC rejection, and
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
- [Plot real per-seed trade-off points, coverage annotations, and partial-outage markers](/quest/m1/bias-honest-tradeoff-charts.md) - consumes updated A/V freeze and coverage metrics
