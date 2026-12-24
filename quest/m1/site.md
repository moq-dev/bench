# [L] Build the bench.moq.dev site, R2 upload pipeline and run workflow

## Goal

Build everything `bench.moq.dev` needs for its first A/V publication, so that
launching is one validated run: the static site with both A/V views, the upload
of immutable run bundles to R2, and the monthly + `workflow_dispatch`
`azure-x64` workflow. Build it against real bundles from local runs.

No benchmark number goes public here. Preview deployments that carry results
must not be publicly reachable or indexed.

## Plan

Decided 2026-12-24 (afk, `/quest-afk`, after the maintainer answered "you can
launch whenever" to splitting this work): build the site now and
[launch it](/quest/m1/site-and-schedule.md) as its own quest (alternative:
start only once all nine A/V rows are verified).

Decided 2026-12-17 (maintainer, `/quest-plan`): ✅ deploy `bench.moq.dev`
directly from `moq-dev/bench` (static Astro/HTML + R2 artifacts, linked from
`moq.dev`), refreshed monthly + on-demand on `azure-x64`, keeping Bufferbloat
and LiveTok-parity suites in separate views and surfacing transparent raw
metrics paired with coverage rather than an opaque magic composite.

- **Static site (`site/`):**
  - Build a fast static Astro/HTML site for Cloudflare Pages/Workers, with a
    shell the [Voice view](/quest/m2/voice-site.md) can extend.
  - Separate top-level tabs for **Bufferbloat & dynamic-rate** vs
    **LiveTok-parity lossy & capped** suites.
  - Primary tables show raw steady-state metrics alongside first-class startup
    metrics with median + IQR across the 3 seeds: VMAF + `frames_received_pct`,
    ViSQOL v3 + `audio_coverage_pct` + `silence_pct`, audio & video latency
    (p50/p95), freeze % / max freeze, effective FPS, lip-sync offset (ms +
    ITU-R BT.1359 pass %), and startup (`time_to_first_frame_ms`,
    `time_to_720p_ms`, `time_to_first_audio_ms`).
  - Per-cell drill-down modal/page displays exact commit SHAs/versions,
    `adapter.json`, `presentation.json`, `impairment.report.json`, per-frame
    latency/sync timeline charts (showing warmup vs scored steady-state phases),
    layer attribution, and an embedded side-by-side MP4 player.
  - Historical trend view across monthly runs (strictly partitioned by
    `epoch` / `schema_version`, never mixing incompatible epochs).
  - Show results as measured, including every cell where MoQ loses.
- **R2 publishing & monthly `azure-x64` workflow (`.github/workflows/bench.yml`):**
  - Monthly cron + `workflow_dispatch` workflow running on `azure-x64` (never
    on GitHub-hosted runners or pull requests). Leave the cron off until launch.
  - Runs the full A/V matrix under the exclusive benchmark lock.
  - Uploads immutable `runs/<epoch>/<run-id>/...` bundles to R2 and updates
    `latest.json` ONLY when every single required cell succeeded and passed
    anti-tamper verification (all-or-nothing).
  - Write secrets live only in a protected-branch environment.
- **Verify:** render a bundle from a real local run, prove that a bundle with a
  missing or failed cell cannot update `latest.json`, and check the site in a
  browser on desktop and phone sizes.

## Related

- [moq-dev/bench#6](https://github.com/moq-dev/bench/issues/6) - parent site issue
