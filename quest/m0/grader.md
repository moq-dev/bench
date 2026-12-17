# [L] Black-box A/V media stamper, aligner, and perceptual grader

## Goal

Build the shared black-box input media generator and output grader under
`grader/` so every transport adapter (MoQ JS/Native, Chrome/Pion/`str0m`
WebRTC, LiveKit, mediasoup) is graded identically on captured Y4M video + 48 kHz
WAV audio with zero transport-specific hooks, emitting a versioned JSON report
and a playable side-by-side MP4 comparison clip.

## Plan

Decided 2026-12-17 (maintainer, `/quest-plan`): ✅ black-box media stamping
using a 720p30 talking-head clip from `corpus.moq.dev` + 48 kHz real speech
with optical frame-ID barcodes and audio sync markers, scoring VMAF + received
coverage, ViSQOL v3 full-band audio MOS + coverage, glass-to-glass latency,
freeze ratio/max freeze, effective FPS, lip-sync offset (ms + ITU-R BT.1359
pass %), TTFF, and downloadable side-by-side recordings (rejected: synthetic
test patterns without VMAF/ViSQOL; LiveTok-style opaque composite-only
grading).

Implementation steps:

- **Fixture & stamper (`grader/stamp`):**
  - Fetch and cache by sha256 a 720p30 talking-head lossless clip from
    `corpus.moq.dev` and a 48 kHz speech WAV (failing loud on fetch/hash
    mismatch).
  - Stamp each video frame with an error-tolerant optical frame-ID barcode
    strip that decodes reliably after H.264 compression down to ~200 kbps /
    240p scaling, keeping the main picture region clean so VMAF crops/masks the
    barcode strip before scoring against the matched reference frame.
  - Embed deterministic audio sync markers / cross-correlation anchors beside
    natural speech so both ViSQOL v3 MOS and audio arrival timing are measured
    on the same output WAV.
- **Decoder, aligner & grader (`grader/grade`):**
  - Read captured output Y4M + WAV + capture wall-clock frame/audio timestamp
    logs, decode optical frame IDs, align audio by cross-correlation, and emit
    a versioned JSON schema (`schema_version = 1`):
    - Video: `latency_ms` (p50/p95), frame-matched `vmaf` (mean/p05),
      `frames_received_pct`, `freeze_pct`, `max_freeze_ms`, `effective_fps`,
      resolution histogram, `ttff_ms`.
    - Audio: `latency_ms` (p50/p95), `visqol_mos` (48 kHz full-band),
      `audio_coverage_pct`, `silence_pct`, underrun count.
    - A/V sync: `lip_sync_ms` (signed audio-minus-video p50/p95) and
      ITU-R BT.1359 pass rates (`within_10ms_pct`, `within_45ms_pct`).
    - Per-frame JSONL timeline for charts and layer attribution.
  - Render a playable side-by-side MP4 (reference vs received with live
    latency, freeze, and lip-sync HUD overlay) for visual verification.
  - Wire ViSQOL v3 into `flake.nix` (or `visqol-rs` once verified for 48 kHz
    full-band conformance; fail loud if unavailable).
- **Anti-tamper grader self-tests (`quest.toml` `pr` tier):**
  - Golden unit tests feeding known synthetic degraded captures (+500 ms audio
    lag, 1 s video freeze, 50% dropped frames, 240p blur, 500 ms silent audio
    gap, dropped tail) and asserting the grader detects each exact defect
    within tight tolerances.
  - Assert conditional scores (`vmaf`, `visqol_mos`) are always serialized
    paired with coverage (`frames_received_pct`, `audio_coverage_pct`,
    `freeze_pct`, `silence_pct`).

## Closes

- [moq-dev/bench#2](https://github.com/moq-dev/bench/issues/2)
