# [S] Surface resolution mix, rung keyframe/skip churn, and FPS-cap context in A/V reports and site

## Goal

Surface already-recorded per-seed diagnostic context — `resolution_histogram`,
per-rung publisher `keyframes`/`skipped`/`bytes` counts, and sender layer FPS
targets (e.g. LiveKit's 20 fps lower rungs) — in `results.md`, `site/` cell
drill-downs, and scenario comparison tooltips without mutating published Epoch 1
`run.json` schemas (`1: [14]`), so anomalies like 180p lock-in (`VMAF 26–34`),
ABR keyframe thrashing (`130` keyframes / `47 MB` wasted), `@moq/publish`
keyframe storms (`318` keyframes / `886` skipped), and LiveKit's `66%`
20 fps `frames_received_pct` are immediately self-explanatory.

## Plan

Decided 2027-01-01 (agent, `/quest-plan` from A/V Epoch 1 diagnostic analysis of
run `2026-12-29T2219Z-588435b`):

- ✅ Derive these diagnostic summaries from existing published `report.json` and
  `adapter.json` fields (and `run.json` seed metadata where already present)
  without breaking Epoch 1 `run.json` schema `14` (`AGENTS.md` Rule 6).
- ✅ Keep all presentation neutral and purely factual (`AGENTS.md` Rule 7):
  report resolution share, keyframe/skip counts, and declared rung frame rates
  alongside existing metrics without inventing composite scores or editorial
  labels (rejected: hiding 20 fps frame drops by changing `frames_received_pct`
  formulas, which would break Epoch 1 immutability and mask frame-rate trade-offs).

Implementation steps:

- **Publisher (`publish/report.py`, `publish/run.py`)**:
  - Include a compact `Resolution` column or inline summary (e.g. `180p 100%`,
    `360p 71% / 180p 29%`) and rung churn summary (`keyframes`, `skipped`,
    active rungs) in `results.md` and per-cell report metadata derived from
    each seed's `report.json` (`video.resolution_histogram`) and `adapter.json`
    (`publisher_reports[-1].renditions`, `layers`/`ladder`).
  - Surface sender target FPS per layer when lower rungs run below source 30 fps
    (e.g. LiveKit `h180`/`h360` at 20 fps) so `frames_received_pct ≈ 66%` with
    `0%` freeze is paired with its framerate context rather than looking like
    33% packet loss.
- **Site (`site/src/`)**:
  - Render resolution distribution, per-rung `frames` / `keyframes` / `skipped`
    / `bytes`, and declared rung FPS on cell drill-downs and in progressive
    disclosure details on scenario views, reading gracefully from both retained
    Epoch 1 runs and staged Epoch 2 runs.
  - Add unit tests in `publish/test_publish.py` and `site/test/` covering
    missing/optional fields on older runs, keyframe-storm / zero-decoded-720p
    thrash fixtures, and LiveKit 20 fps rung context.
- Run `just check`.

## Related

- [Redesign A/V scenario and compare pages for scannability and progressive disclosure](/quest/m3/redesign-av-scenario-and-compare.md) - coordinates progressive disclosure layout on A/V scenario pages
- [Add per-phase dynamic metrics and tighten recovery scoring in A/V Epoch 2](/quest/m4/av-epoch-2-phase-metrics-and-recovery.md) - adds per-phase resolution and latency breakdowns in Epoch 2
