# [M] Add deterministic real-world packet-trace replay engine in runner/netns.py

## Goal

Extend `runner/netns.py` and `runner/supervisor.py` to replay pinned,
deterministic real-world cellular (LTE/5G) and Wi-Fi bandwidth/delay/loss
traces in staged A/V Epoch 3 (`profiles/epoch-3/`) alongside the existing
isolating step profiles (`VISION.md` North-Star Bet #4), preserving kernel
readback, deterministic per-seed offset/loss draws, and `>= 50%` anti-bypass
verification in `impairment.report.json` (`AGENTS.md` Rules 2 & 5).

## Plan

Decided 2027-01-01 (maintainer, `/quest-plan` vision backlog audit):

- ✅ Replay pinned, open-license real-world cellular/Wi-Fi traces deterministically
  inside Linux `tc netem` / `tbf` via our existing persistent `tc` pipe
  (rejected: physical radio labs, non-deterministic live network tests, or
  external trace-runner daemons that bypass `impairment.report.json`).
- ✅ Keep trace scenarios compact (e.g., 2 representative traces: one mobile
  LTE/5G driving/handover trace and one congested Wi-Fi trace) so every
  scenario isolates a distinct real-world failure mode without matrix bloat
  (`VISION.md` Anti-Goals).

Implementation steps:

- **Define pinned trace format & Epoch 3 profile schema**:
  - Select 2 open-license real-world traces (e.g., Mahimahi Verizon/TMobile LTE
    and noisy Wi-Fi traces, redistributed or fetched and SHA-256 pinned in
    `profiles/epoch-3/` with attribution and license notes) normalized to a
    compact deterministic time-series schedule (e.g., 100–250 ms steps of
    `at_ms`, `bits_per_second`, optional `delay_ms` / `loss` bounded to the
    scenario's `duration_s`).
  - Lock trace file SHA-256 digests in `profiles/LOCK.json` (`test_epochs.py`)
    so published Epoch 3 trace schedules are immutable forever (`AGENTS.md`
    Rule 6).
- **Implement persistent high-frequency `tc` replay in `runner/netns.py` &
  `runner/supervisor.py`**:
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
    trace parsing, SHA-256 lock verification, and late-tick rejection.
- Run `just check` and `just ci`.

## Required

- [Verify Epoch 2 HLS, QMux WebSocket, latency budgets, and TCP bufferbloat](/quest/m4/verify-epoch-2-hls-ws-and-bundle.md) - Epoch 2 cuts over before Epoch 3 profiles are staged

## Hosts

- linux - live two-netns `tc` trace-replay oracle tests run on Linux

## Related

- [Add multi-content deterministic A/V corpus (60 fps gaming and sharp-text screen share)](/quest/m10/av-multi-content-corpus.md) - sibling staged A/V Epoch 3 realism upgrade
- [Add WHEP playback arm in staged A/V Epoch 3](/quest/m10/whep-playback-arm.md) - sibling staged A/V Epoch 3 contender
