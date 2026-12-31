# [M] Harden capture, resume, and publish verification parity and anti-tamper evidence binding

## Goal

Eliminate verification drift between fresh capture, `--resume`, and `publish`
across both A/V and Voice suites, bind A/V and Voice impairment/rebind summary
fields and schedules strictly to raw kernel evidence (`AGENTS.md` Rules 2, 4,
5), and fix contention-monitor bugs in `runner/host.py` so every tampered or
malformed bundle fails closed at capture time rather than hours later during
`publish`.

## Plan

Decided 2026-12-31 (orchestrator, `/quest-plan` from repo-wide read-only bug
hunt):

- ✅ Run `resources.measure()` inside both A/V and Voice `verify_seed()` and
  unify shared runner/Voice verification helpers (`--resume` version pinning,
  `_expected_moq_revision`, `ip:port` parsing, `capture()` teardown) rather
  than duplicating checks in `publish/` (rejected: keeping resource validation
  publish-only and letting broken `server_pid` or sparse `host.jsonl` runs pass
  capture/`--resume`).
- ✅ Keep `publish/run.py` and `site/src/lib/data.ts` strict on trailing `Z`
  UTC timestamps for `contention_reruns[].timestamp_utc` so R2 cannot lock a
  `+00:00` record that subsequently breaks `site/` builds (rejected: relaxing
  `site/src/lib/data.ts` to accept arbitrary UTC offsets).

Implementation steps:

- **Capture / `--resume` / `publish` resource & version parity**:
  - Move `publish/resources.py` (or share it cleanly from `runner/`) and invoke
    `resources.measure()` inside both `runner/bundle.py:verify_seed()` and
    `runner/voice/bundle.py:verify_seed()` so invalid `server_pid` lineage,
    missing endpoint PIDs, fewer than 2 `host.jsonl` samples inside the
    scored/active window, or duplicate/cyclic/regressing process CPU entries
    fail closed immediately at capture and `--resume`.
  - Pass `reused=lambda cell, ...: pin(cell, ...)` in
    `runner/__main__.py:154-171` (matching `runner/voice/run.py:199-203`) so
    resumed A/V runs refuse mixed component versions between reused and freshly
    captured seeds.
  - Consolidate duplicated `_expected_moq_revision` / `PIN` checks
    (`runner/transport.py:211-220,244-256` and
    `runner/voice/contract.py:73-79,352-360`), five hand-rolled `ip:port`
    parsers (`transport.py`, `flows.py`, `voice/contract.py`, `wire.py`,
    `netns.py`), and dead duplicates (`MAY_BE_EMPTY` in `runner/bundle.py:20`,
    `"relay_sessions"` in `runner/transport.py:54` `SPLIT`).
- **Bind A/V `impairment.report.json` summaries and schedules to raw kernel
  evidence** (`AGENTS.md` Rules 2, 5):
  - In `runner/transport.py:verify()`, check each `steps[i]["scheduled_ms"]`
    against `origin_ms + 1000 * warmup_s + steps[i]["at_ms"]`.
  - Pass `origin_ms` / `anchor_ms` into
    `runner/cross_traffic.py:verify_cross_traffic_evidence()` and verify
    `scheduled_start_ms` / `scheduled_stop_ms` against the profile's
    `cross_traffic_schedule()`.
  - Cross-check `cross_traffic.offered_bytes` and `delivered_bytes` against
    `cross_traffic_counters(report["snapshots"][-1], cross_direction)`, and
    record the innermost bottleneck qdisc backlog (`bottleneck_qdisc()`) in
    `wire_series.jsonl` when cross-traffic is active so `peak_backlog_bytes`
    can be cross-checked directly against raw `wire_series.jsonl` readings
    (rather than outermost `qdiscs[0]`, which also holds netem delay bytes).
  - Recompute `report[direction]["bytes"]` (used for the `>= 50%` byte floor)
    and pre-step/post-step traffic flow directly from `report["snapshots"]`
    (matching Voice `verify_impairment()`).
- **Bind Voice `nat-rebind` timing and recovered native `raw_timestamps`**:
  - In `runner/voice/impairment.py:77-99,196-197`, verify `nat-rebind`
    `scheduled_ms == anchor_ms + policy["rebind_ms"]` and check `rebound_ms`
    (not only pre-rotation `timestamp_ms`) against `STEP_LATE_MS`, updating
    `runner/test_voice.py:1433`'s fixture to use a realistic schedule.
  - In `runner/voice/presentation.py:95-104`, validate `raw["audio"]` on
    recovered native Voice calls (types, timestamps within `window`, and
    consistency with `reply-timeline.jsonl`) instead of skipping validation
    after checking `origin_ms`.
- **Fix `runner/host.py` contention-log verification hole**:
  - In `host.verify_log()` (`runner/host.py:451-485`), reject 1-sample logs and
    accumulate/check CPU saturation across sub-1 s sample intervals so a
    100%-saturated log sampled every 0.5 s cannot pass contention verification.
    (Leave `Outside.read()`'s one-scan `lost_ns` carry unchanged: unreaped
    zombies remain readable in `/proc`, whereas keeping `lost_ns` across scans
    would accumulate permanent negative balances from kernel threads and
    `SIGCHLD`-ignored children and under-count real contention.)
- **Timestamp parity between `publish/run.py` and `site/src/lib/data.ts`**:
  - Require trailing `Z` on `contention_reruns[].timestamp_utc` in
    `publish/run.py:71-79` to match `site/src/lib/data.ts:210-212`.
- **Mechanical proofs**:
  - Add a capture / `--resume` / `publish` parity test proving that every
    bundle accepted by `runner.bundle.verify_seed()` /
    `runner.voice.bundle.verify_seed()` passes `publish.run.capture()` /
    `publish.voice.capture()`, and that tampering with `snapshots`,
    `steps[].scheduled_ms`, `cross_traffic` schedule/counters, `rebound_ms`,
    `raw_timestamps["audio"]`, `server_pid`, 1-sample/sub-1 s saturated
    `host.jsonl`, or `+00:00` `timestamp_utc` fails identically at all three
    boundaries.
  - Add unit tests in `runner/test_batch.py` / `runner/test_runner.py` for
    1-sample and sub-1 s saturated spacing in `host.verify_log()` /
    `Contention.check()`.
- Run `just check` and `just ci`.

## Related

- [Fix cross-traffic accounting, sink lifecycle, and FlowObserver TCP scaling](/quest/m4/fix-cross-traffic-accounting-and-flow-observer.md) - shares `runner/cross_traffic.py` and `runner/transport.py` cross-traffic verification
- [Fix macOS publish support, flake publish guard, Worker range/HEAD, and cache scopes](/quest/m3/fix-publish-macos-worker-and-cache-scopes.md) - sibling publish/Worker atomicity and infrastructure fixes

## Required

- [Verify and cut over to Voice Epoch 4](/quest/m3/verify-voice-epoch-4.md) - freezes runner and publisher verification inputs until the rehearsed Epoch 4 cutover completes
