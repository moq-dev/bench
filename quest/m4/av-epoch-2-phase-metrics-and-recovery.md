# [M] Add per-phase dynamic metrics for stepped A/V scenarios in Epoch 2

## Goal

Extend staged A/V Epoch 2 (`profiles/epoch-2/`) grading, publishing, and site
drill-downs with per-phase summaries (`pre_drop`, `during_drop`,
`post_recovery`) for every stepped dynamic scenario (`cellular-step`,
`cellular-deep`, `av-bloat`, `bw-drop`, `tcp-bloat`), without altering
immutable Epoch 1 (`profiles/epoch-1/`, `runs/1/...`) or redefining existing
`video.recovery.*` metric keys across epochs.

## Plan

Decided 2027-01-01 (agent, `/quest-plan` from A/V Epoch 1 diagnostic analysis of
run `2026-12-29T2219Z-588435b`):

- ✅ Stage per-phase dynamic metrics in A/V Epoch 2 only, keeping published
  Epoch 1 (`1: [14]`) immutable (`AGENTS.md` Rule 6).
- ✅ Keep existing `video.recovery.time_to_720p_ms` and
  `video.recovery.time_to_latency_ms` definitions and keys unchanged across
  Epoch 1 and Epoch 2, and pair them with deterministic per-phase metrics
  (`pre_drop`, `during_drop`, `post_recovery`) rather than redefining existing
  published keys or proliferating parallel recovery keys. The `during_drop` and
  `post_recovery` freeze, coverage, latency, VMAF, and resolution summaries
  directly expose frozen single-resolution encoders and post-step recovery
  progress even when `time_to_latency_ms` is null inside a 10 s tail or a
  1–2 Mbps link legitimately stays below 720p (rejected: redefining
  `video.recovery.time_to_720p_ms` in place, which breaks cross-epoch key
  meaning; extending every dynamic tail by 30 s, which triples matrix runtime).
- ✅ Split phases on the kernel-applied `drop_ms` and `recovery_ms` timestamps
  that `step_options()` (`runner/__main__.py`) already passes to the grader
  (matching `video.recovery.*`), rather than declared `at_s` times.
- ✅ Keep `grader/video.py` strictly black-box over media files: compute
  per-phase media metrics in the grader and compute per-phase
  `link.bitrate_bps` from kernel boundary counter snapshots taken in
  `runner/transport.py` (using the port-filtered `media_delivered` counters
  when cross-traffic such as `tcp-bloat` is active, and matching whole-run
  `scored()` counters otherwise) rather than summing the shared outer queue in
  `wire_series.jsonl`, so competing TCP Cubic bytes are never miscounted as
  media and the three phase byte deltas sum to whole-run `scored_bytes`.
- ✅ Assign phase membership unambiguously (documented in `grader/README.md`):
  source frame ID (`frame_id * FRAME_MS`) partitions `frames_received_pct`,
  `vmaf.mean`, and `resolution_histogram` (so dip frames delayed across the
  recovery boundary never inflate `post_recovery` coverage above 100%), while
  presentation time (`capture_ms`) clipped to phase boundaries partitions
  `freeze_pct` and `latency_ms.p95`.

Implementation steps:

- **Grader (`grader/video.py`, `grader/grade.py`, `grader/av/registry.py`, `profiles/av/schema.toml`, `grader/README.md`)**:
  - For A/V Epoch 2+ stepped scenarios where `--drop-ms` and `--recovery-ms`
    are supplied, partition the scored clip into `pre_drop`
    (`[warmup_ms, drop_ms)`), `during_drop` (`[drop_ms, recovery_ms)`), and
    `post_recovery` (`[recovery_ms, end_ms)`).
  - Compute per-phase `video.latency_ms.p95`, `video.freeze_pct`,
    `video.frames_received_pct`, `video.vmaf.mean`, and
    `video.resolution_histogram` (plus `audio.latency_ms.p95` and
    `audio.silence_pct`) in `report.json` under an Epoch 2+ `phases` section,
    and register the new Epoch 2 summary metrics in `profiles/av/schema.toml`
    and `grader/av/registry.py` (`since_schema`) with proper `with` pairings
    (`AGENTS.md` Rule 6).
  - Document the source-time vs presentation-time phase partitioning rules in
    `grader/README.md`.
  - Add synthetic golden and oracle unit tests in `grader/test_golden.py` and
    `grader/test_oracles.py` proving Epoch 1 outputs are bit-for-bit unchanged,
    delayed dip frames stay charged to `during_drop` coverage (never pushing
    `post_recovery` above 100%), and Epoch 2 phase partitions match injected
    step profiles.
- **Runner, Publisher & Site (`runner/transport.py`, `publish/run.py`, `publish/report.py`, `publish/synthetic.py`, `site/`)**:
  - Snapshot kernel delivered-byte counters in `runner/transport.py` at the
    applied phase boundaries (`warmup_ms`, `drop_ms`, `recovery_ms`, `end_ms`)
    using the same media-only (`clsact` `media_delivered`) vs link counter
    selection as whole-run `scored()`, recording per-phase delivered bytes in
    `impairment.report.json` so `tcp-bloat` never counts competing TCP Cubic
    bytes as media; add an invariant test verifying phase delivered bytes sum
    to whole-run `scored_bytes`.
  - Compute per-phase `link.bitrate_bps` in `publish/run.py` from those
    boundary readings and aggregate all per-phase metrics across seeds into
    Epoch 2 `run.json` (with staged `schema_version` bump).
  - Render compact phase summaries (`Pre → Dip → After`) in `results.md` and
    Epoch 2 scenario/cell drill-downs in `site/`, keeping Epoch 1 rendering
    untouched.
- Run `just check` and Epoch 2 tests (`BENCH_AV_EPOCH=2`).

## Required

- [Verify and cut over to Voice Epoch 4](/quest/m3/verify-voice-epoch-4.md) - freezes shared grader and publisher inputs until the rehearsed Voice Epoch 4 cutover completes

## Related

- [Verify Epoch 2 HLS, QMux WebSocket, latency budgets, and TCP bufferbloat](/quest/m4/verify-epoch-2-hls-ws-and-bundle.md) - cuts over Epoch 2 once all Epoch 2 metrics and arms are rehearsed
- [Surface resolution mix, encoder disclosure, rung churn, and FPS-cap context in A/V reports and site](/quest/m3/surface-av-resolution-churn-and-fps-context.md) - pairs resolution, software-encoder disclosure, and churn visibility across both Epoch 1 and Epoch 2
