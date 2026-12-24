# [L] Public interactive index site (bench.moq.dev), R2 artifacts, and monthly azure-x64 schedule

## Goal

Build and deploy the static Astro/HTML interactive index at `bench.moq.dev`
directly from `moq-dev/bench`, publish immutable epoch-versioned run bundles
(JSON reports, `impairment.report.json`, `adapter.json`, per-frame JSONL
timelines, and playable side-by-side MP4 clips) to R2, automate monthly +
`workflow_dispatch` runs on `azure-x64` with all-or-nothing publication, and
file the `moq.dev` link and maintainer promotion issue once live.

## Plan

Decided 2026-12-17 (maintainer, `/quest-plan`): ✅ deploy `bench.moq.dev`
directly from `moq-dev/bench` (static Astro/HTML + R2 artifacts, linked from
`moq.dev`), refreshed monthly + on-demand on `azure-x64`, keeping Bufferbloat
and LiveTok-parity suites in separate views and surfacing transparent raw
metrics paired with coverage rather than an opaque magic composite.

Implementation steps:

- **Static site (`site/`):**
  - Build a fast static Astro/HTML site deployed to `bench.moq.dev` via
    Cloudflare Pages/Workers.
  - Separate top-level tabs for **Bufferbloat & dynamic-rate** vs
    **LiveTok-parity lossy & capped** suites.
  - Primary tables show raw steady-state metrics alongside first-class startup
    metrics with median + IQR across the 3 seeds: VMAF + `frames_received_pct`,
    ViSQOL v3 + `audio_coverage_pct` + `silence_pct`, audio & video latency
    (p50/p95), freeze % / max freeze, effective FPS, lip-sync offset (ms +
    ITU-R BT.1359 pass %), and startup (`time_to_first_frame_ms`,
    `time_to_720p_ms`, `time_to_first_audio_ms`).
  - Per-cell drill-down modal/page displays exact commit SHAs/versions,
    `adapter.json`, `impairment.report.json`, per-frame latency/sync timeline
    charts (showing warmup vs scored steady-state phases), layer attribution,
    and an embedded side-by-side MP4 player.
  - Historical trend view across monthly runs (strictly partitioned by
    `epoch` / `schema_version`, never mixing incompatible epochs).
- **R2 publishing & monthly `azure-x64` workflow (`.github/workflows/bench.yml`):**
  - Monthly cron + `workflow_dispatch` workflow running on `azure-x64` (never
    on GitHub-hosted runners or pull requests).
  - Runs the full `(9 adapters × dual 1:1 scenarios × 3 seeds)` matrix under
    the exclusive benchmark lock.
  - Uploads immutable `runs/<epoch>/<run-id>/...` bundles to R2 and updates
    `latest.json` ONLY when every single required cell succeeded and passed
    anti-tamper verification (all-or-nothing).
- **Launch & promotion:**
  - Verify a full validated run renders cleanly on `bench.moq.dev` with working
    side-by-side video playback.
  - File a follow-up issue in `moq-dev/moq.dev` to link `bench.moq.dev` from
    `moq.dev` and ask the maintainer to try and promote it.

## Required

- [Verify all 4 v1 MoQ adapters end-to-end](/quest/m0/adapters-moq/README.md) - all 4 MoQ rows validated through `runner/`
- [Verify all 5 v1 WebRTC adapters end-to-end](/quest/m0/adapters-webrtc/README.md) - all 5 WebRTC rows validated through `runner/`

## Closes

- [moq-dev/bench#6](https://github.com/moq-dev/bench/issues/6)
