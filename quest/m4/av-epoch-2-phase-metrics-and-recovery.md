# [M] Add per-phase dynamic metrics and tighten recovery scoring in A/V Epoch 2

## Goal

Extend staged A/V Epoch 2 (`profiles/epoch-2/`) grading, publishing, and site
drill-downs with per-phase summaries (`pre_drop`, `during_drop`,
`post_recovery`) for every stepped dynamic scenario (`cellular-step`,
`cellular-deep`, `av-bloat`, `bw-drop`, `tcp-bloat`), and tighten
`video.recovery.*` so single-resolution encoders cannot report `0 ms` recovery
while heavily frozen and dynamic recovery stays legible when 10 s tails leave
`time_to_latency_ms` null—without altering immutable Epoch 1 (`profiles/epoch-1/`,
`runs/1/...`).

## Plan

Decided 2027-01-01 (agent, `/quest-plan` from A/V Epoch 1 diagnostic analysis of
run `2026-12-29T2219Z-588435b`):

- ✅ Stage per-phase dynamic metrics and tightened recovery scoring in A/V Epoch 2
  only, keeping published Epoch 1 (`1: [14]`) immutable (`AGENTS.md` Rule 6).
- ✅ Keep `video.recovery.time_to_720p_ms` and `video.recovery.time_to_latency_ms`
  for continuity, tighten `time_to_720p_ms` to require a non-frozen recovery
  window (not merely 15 decoded 720p frames across a 27% freeze), and add
  deterministic phase-window metrics (`pre_drop`, `during_drop`, `post_recovery`)
  split on the scenario's declared step timestamps (`at_s`) so every stack's
  steady-state, dip, and post-step behavior is visible even when full return
  within `baseline.p95 + 50 ms` exceeds the 10 s tail or when a 1–2 Mbps link
  legitimately stays below 720p (rejected: extending every dynamic scenario's
  tail by 30 s, which triples matrix runtime without solving sub-720p links).

Implementation steps:

- **Grader (`grader/video.py`, `grader/grade.py`, `grader/av/registry.py`)**:
  - For A/V Epoch 2+ stepped scenarios (having declared `steps` or
    `cross_traffic` start/stop windows), partition the scored timeline into
    `pre_drop`, `during_drop`, and `post_recovery` windows anchored to the
    scenario's step times (relative to warmup end).
  - Compute per-phase `video.latency_ms.p95`, `video.freeze_pct`,
    `video.frames_received_pct`, `video.vmaf.mean`, `link.bitrate_bps`, and
    `video.resolution_histogram` (plus `audio.latency_ms.p95` and
    `audio.silence_pct`) in `report.json` under an Epoch 2+ `phases` section
    and register the summary metrics in `grader/av/registry.py` with proper
    `with` pairings (`AGENTS.md` Rule 6).
  - Tighten `grader/video.py::recovery()` under Epoch 2+ so `time_to_720p_ms`
    requires a freeze-free (`freeze_ms == 0`) sustained 1 s 720p window rather
    than returning `0 ms` for a single-resolution encoder that froze through the
    dip.
  - Add synthetic golden and oracle unit tests in `grader/test_golden.py` and
    `grader/test_oracles.py` proving Epoch 1 outputs are bit-for-bit unchanged
    and Epoch 2 phase partitions match injected step profiles.
- **Publisher & Site (`publish/run.py`, `publish/report.py`, `publish/synthetic.py`, `site/`)**:
  - Aggregate per-phase metrics across seeds into Epoch 2 `run.json` (with
    staged `schema_version` bump) and render phase tables (`Pre → Dip → After`)
    in `results.md` and Epoch 2 scenario/cell drill-downs in `site/`, keeping
    Epoch 1 rendering untouched.
- Run `just check` and Epoch 2 tests (`BENCH_AV_EPOCH=2`).

## Related

- [Verify Epoch 2 HLS, QMux WebSocket, latency budgets, and TCP bufferbloat](/quest/m4/verify-epoch-2-hls-ws-and-bundle.md) - cuts over Epoch 2 once all Epoch 2 metrics and arms are rehearsed
- [Surface resolution mix, encoder disclosure, rung churn, and FPS-cap context in A/V reports and site](/quest/m3/surface-av-resolution-churn-and-fps-context.md) - pairs resolution, software-encoder disclosure, and churn visibility across both Epoch 1 and Epoch 2
