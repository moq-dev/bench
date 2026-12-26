# [M] Add p99 latency, post-step recovery metrics, and A/V link-rate series

## Goal

Extend the epoch-1 A/V and Voice schemas before first publication to report
`p99` latency, post-step recovery times on dynamic A/V profiles, and 100 ms A/V
link-layer throughput/backlog/drop time series (`wire_series.jsonl`), while
keeping `livetok-parity/bw-drop` at 0 ms delay with explicit disclosure and
removing the stale `moq#13385` note from `publish/voice.json`.

## Plan

Decided 2026-12-25 (maintainer, `/quest-plan`):

- ✅ Gate both the A/V and Voice epoch-1 launches on these pre-lock schema and
  metric additions (rejected: ship epoch 1 without `p99`, recovery metrics, and
  A/V link time series and defer to epoch 2).
- ✅ Keep `[scenarios.bw-drop]` in `profiles/epoch-1/scenarios.toml` at 0 ms propagation
  delay for strict LiveTok parity and disclose the ~0 ms loopback RTT
  prominently in `publish/catalog.json` beside `cellular-step` and `av-bloat`
  (rejected: add symmetric 40 ms delay to `bw-drop`).
- ✅ Define dynamic-profile post-step recovery using a 1 s sustained window:
  `time_to_720p_recovery_ms` is the time from step-up to the first fresh
  1280×720 frame starting a 1,000 ms span with at least 15 fresh frames and
  zero non-720p frames (`0` if unbroken 720p across step-up, `null` if never
  regained); `time_to_latency_recovery_ms` is the time from step-up to the
  first fresh frame starting a 1,000 ms span with at least 15 fresh frames all
  at or below `pre_drop_p95 + 50 ms` of that seed's pre-drop scored baseline
  (`0` if unbroken within threshold across step-up, `null` if never regained).

Implementation steps:

1. **Add `p99` latency and bump epoch-1 schemas**:
   - Update `percentiles()` in `grader/report.py` to return
     `{"p50": ..., "p95": ..., "p99": ...}` using `np.percentile(values, [50, 95, 99])`.
     This automatically covers A/V `video.latency_ms`, `audio.latency_ms`,
     `av_sync.lip_sync_ms`, and Voice `downlink.latency_ms`.
   - Bump `grader/report.py` `SCHEMA_VERSION` from `9` to `10` (keeping `9` in
     `SUPPORTED_SCHEMA_VERSIONS`), bump `grader/voice/report.py`
     `SCHEMA_VERSION` from `14` to `15`, and update
     `profiles/voice-epoch-1/policy.toml` `schema_version = 15`.
   - Add `video.latency_ms.p99`, `audio.latency_ms.p99`,
     `av_sync.lip_sync_ms.p99`, `video.recovery.time_to_720p_ms`, and
     `video.recovery.time_to_latency_ms` to `runner/bundle.py` (`METRICS`) and
     `publish/catalog.json` (paired with coverage/freeze rules, neutral
     `better: "lower"`), and add `downlink.latency_ms.p99` to `publish/voice.json`.

2. **Compute post-step recovery metrics in `grader/video.py`**:
   - Add optional `--drop-ms <float>` and `--recovery-ms <float>` flags to
     `grader/grade` / `grader/grade.py` (milliseconds relative to `origin_ms`,
     passed per capture job from `runner/batch.py` + `runner/__main__.py` using
     the observed step-down and step-up `applied_ms - origin_ms` in
     `impairment.report.json`; omitted on stationary profiles).
   - Compute `video.recovery` (`{"time_to_720p_ms": ..., "time_to_latency_ms": ...}`)
     in `grader/video.py` using the 1 s sustained rule above when `--drop-ms` and
     `--recovery-ms` are supplied (omitting `video.recovery` or marking recovery
     metrics dynamic-only on stationary scenarios so `null` strictly means
     "never recovered" rather than "not applicable"), and validate it in
     `grader/report.py:serialize`.

3. **Sample 100 ms A/V link-layer series (`wire_series.jsonl`)**:
   - In `runner/transport.py:supervise()`, reuse the already-open `tc -j -s -batch -`
     pipes (`LINKS["up"]`, `LINKS["down"]`) to append one JSONL record every
     100 ms to `work / "evidence/wire_series.jsonl"` containing `time_ms` plus
     per-direction outermost-qdisc `bytes`, `backlog`, and total `drops` across
     qdiscs (zero extra processes or threads).
   - Include `wire_series.jsonl` in `runner/bundle.py` (`TRANSPORT`, `EVIDENCE`),
     verify monotonicity and scored-window coverage in `runner/transport.py:verify`
     and `publish/run.py:capture`, and list it in `site/src/lib/files.ts`.

4. **Update disclosures, synthetic generators, and `site/`**:
   - Add a disclosure note in `publish/catalog.json` explaining that
     `livetok-parity/bw-drop` has 0 ms propagation delay for exact LiveTok
     parity (contrast with `bufferbloat/cellular-step` and `av-bloat`).
   - Remove the stale `moq#13385` note from `publish/voice.json` (issue closed).
   - Update `publish/synthetic.py`, `publish/synthetic_voice.py`,
     `publish/run.py`, `site/src/lib/data.ts` (`KNOWN: { av: { 1: [10] }, voice: { 1: [15] } }`),
     `site/src/lib/readout.ts` (`NEVER` regex for recovery fields),
     `site/src/lib/views.ts` (`TABLES`), `site/src/lib/voice/run.ts` (`TABLES`),
     and `site/src/scripts/timeline.ts` (plot actual link throughput and drop
     ticks from `wire_series.jsonl` alongside the configured capacity step).
     Mirror Voice's per-scenario metric gating (`publish/voice.py` `keys()` +
     `site/src/lib/data.ts` `scored()`): mark `video.recovery.*` in
     `publish/catalog.json` as dynamic-only (scenarios whose media link has a
     step-up), include them only on dynamic scenarios in `run.json` and
     scenario/cell `TABLES`, and omit those columns on stationary scenarios
     (`clean`, `3g`, `lossy-wifi`, `low-bw`) so `"never"` only ever denotes a
     real failure to recover after a step-up.

5. **Verify**:
   - Add unit tests in `grader/test_golden.py` (verifying `p99` and unbroken,
     recovered, oscillating, and unrecovered step-up recovery cases),
     `runner/test_runner.py` (`wire_series.jsonl` recording and validation),
     `publish/test_publish.py`, and `site/test/`.
   - Run `just check` and `just ci`.

## Hosts

- linux - `runner/transport.py` netem tests require Linux network namespaces

## Related

- [Publish the first A/V run and launch bench.moq.dev](/quest/m1/site-and-schedule.md) - gated on this schema and metric update
- [Publish the first Voice run on bench.moq.dev/voice](/quest/m2/voice-site-and-schedule.md) - gated on Voice `p99` and stale-note cleanup
- [Enforce WebRTC CPU-limitation gates and widen browser drain tail](/quest/m0/cpu-limitation-and-drain-hardening.md) - parallel pre-launch epoch-1 hardening
- [Surface per-role CPU and RSS metrics from host.jsonl](/quest/m0/per-role-resource-metrics.md) - parallel pre-launch epoch-1 hardening
- [Rehearse the full voice-epoch-1 matrix on the runner](/quest/m2/voice-harness/epoch-1-verify.md) - exercises Voice schema 15 and `p99` before Voice launch
