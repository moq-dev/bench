# [M] Add deterministic real-world packet-trace replay engine in runner/netns.py

## Goal

Scaffold staged A/V Epoch 3 (`profiles/epoch-3/`, `staged = 3` in
`profiles/av/epochs.toml`, carrying Epoch 2 playback rows forward via
`registry.SELECTED.number >= 2`) and extend `runner/netns.py`,
`runner/matrix.py`, `runner/__main__.py`, and `runner/supervisor.py` to replay
pinned, deterministic real-world cellular (LTE/5G) and Wi-Fi
bandwidth/delay/loss traces alongside the existing isolating step profiles
(`VISION.md` North-Star Bet #4), preserving kernel readback, deterministic
per-seed loss draws, and `>= 50%` anti-bypass verification in
`impairment.report.json` (`AGENTS.md` Rules 2 & 5).

## Plan

Decided 2027-01-01 (maintainer, `/quest-plan` vision backlog audit; refined
after round-1 review):

- ✅ Replay pinned, open-license real-world cellular/Wi-Fi traces deterministically
  inside Linux `tc netem` / `tbf` via our existing persistent `tc` pipe
  (rejected: physical radio labs, non-deterministic live network tests, or
  external trace-runner daemons that bypass `impairment.report.json`).
- ✅ Keep trace scenarios compact (e.g., 2 representative traces: one mobile
  LTE/5G driving/handover trace and one congested Wi-Fi trace) so every
  scenario isolates a distinct real-world failure mode without matrix bloat
  (`VISION.md` Anti-Goals).
- ✅ Treat multi-step traces as distinct from 2-step drop/recovery scenarios:
  traces have no single drop or recovery edge, so `video.recovery.*` stays
  `null` on trace scenarios (rather than shoehorning continuous traces into
  `drop_ms`/`recovery_ms`), while `Cell.dynamic`, `step_options()`, and
  `netns.impair()` are updated explicitly to validate trace schedules.

Implementation steps:

- **Scaffold staged A/V Epoch 3 (`profiles/epoch-3/`, `profiles/av/epochs.toml`,
  `runner/matrix.py`)**:
  - Copy `profiles/epoch-2/` to `profiles/epoch-3/`, register `staged = 3` in
    `profiles/av/epochs.toml` (leaving `active = 2` and Epochs 1–2 immutable).
  - Update `runner/matrix.py` so Epoch 2 playback-relay rows (`moq-js-ws`,
    `hls-ll`, `hls-classic`) enable for `registry.SELECTED.number >= 2` (not
    `== 2`) so staged Epoch 3 retains all Epoch 2 contenders.
- **Define pinned trace format & Epoch 3 profile schema**:
  - Select 2 open-license real-world traces (e.g., Mahimahi Verizon/TMobile LTE
    and noisy Wi-Fi traces, redistributed or fetched and SHA-256 pinned in
    `profiles/epoch-3/` with attribution and license notes) normalized to a
    compact deterministic time-series schedule (e.g., 100–250 ms steps of
    `at_ms`, `bits_per_second`, optional `delay_ms` / `loss` bounded to the
    scenario's `duration_s`).
  - Pin staged trace SHA-256 digests in `profiles/epoch-3/policy.toml` (do
    **not** add staged files to `profiles/LOCK.json` while `active = 2`, since
    `test_epochs.py:test_published_profiles` requires `LOCK.json` keys to equal
    published epoch folders; `profiles/LOCK.json` locks Epoch 3 at cutover).
- **Update runner/matrix/netns validation & implement persistent `tc` replay**:
  - Update `runner/matrix.py` (`Cell.dynamic`), `runner/__main__.py`
    (`step_options()`), and `runner/netns.py` (`impair()` step-key validation)
    so trace scenarios support multi-tick `bits_per_second` + optional
    `delay_ms`/`loss` updates without tripping the 2-step drop/recovery
    assertion, and leave single-drop `video.recovery.*` as `null` on trace
    scenarios.
  - Batch/stream trace step commands over the already-open persistent `tc`
    process on `CLOCK_MONOTONIC` without spawning per-step subprocesses,
    preserving queued packets on in-place `tbf`/`netem` changes.
  - Verify step-application timeliness (bounded drift per trace tick, failing
    closed if the supervisor lags past tolerance) and record compact raw
    trace-application proof + start/end/sampled kernel `tc -s qdisc` counters
    in `impairment.report.json` without bloating JSON size.
  - Preserve deterministic `seed` handling for `netem` loss/jitter draws and
    `>= 50%` media-only directional byte floors (`AGENTS.md` Rule 2).
- **Oracle & unit tests**:
  - Extend `runner/test_netem_oracle.py` with a live Linux netns trace-replay
    oracle sending constant-rate UDP/TCP traffic through a multi-step trace and
    verifying delivered throughput tracks each trace epoch within tight bounds
    while `impairment.report.json` passes `verify()`.
  - Add unit tests in `runner/test_runner.py` and `test_epochs.py` covering
    trace parsing, staged digest verification, Epoch 2 row carry-forward on
    `BENCH_AV_EPOCH=3`, and late-tick rejection.
- Run `just check` and `just ci`.

## Required

- [Verify Epoch 2 HLS, QMux WebSocket, latency budgets, and TCP bufferbloat](/quest/m4/verify-epoch-2-hls-ws-and-bundle.md) - Epoch 2 cuts over before Epoch 3 profiles are staged

## Hosts

- linux - live two-netns `tc` trace-replay oracle tests run on Linux

## Related

- [Add multi-content deterministic A/V corpus (60 fps gaming and sharp-text screen share)](/quest/m10/av-multi-content-corpus.md) - builds on the `profiles/epoch-3/` scaffold created here
- [Add WHEP playback arm in staged A/V Epoch 3](/quest/m10/whep-playback-arm.md) - builds on the `profiles/epoch-3/` scaffold and `>= 2` row carry-forward created here
