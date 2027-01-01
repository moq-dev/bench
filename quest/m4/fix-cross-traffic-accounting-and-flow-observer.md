# [M] Fix cross-traffic accounting, sink lifecycle, and FlowObserver TCP scaling

## Goal

Fix verified correctness and anti-tamper accounting bugs in `runner/cross_traffic.py`,
`runner/transport.py`, `runner/flows.py`, `runner/netns.py`, and
`runner/doctor.py` before A/V Epoch 2 (`tcp-bloat`, `hls-tcp`) and Voice Epoch 5
(`caller-bloat`, `tts-bloat`) publish live measurements, extract the inline
cross-traffic sender/sink scripts into an importable module, and prove the
fixes with live `transport.supervise()` and `test_netem_oracle.py` cross-traffic
tests.

## Plan

Decided 2026-12-31 (orchestrator, `/quest-plan` from repo-wide read-only bug
hunt):

- ✅ Fix `CrossTraffic` sink teardown, `transport.scored()` shared-backlog
  misattribution, non-atomic cross-namespace `reading()`, and `FlowObserver`
  per-packet `ss` spawning together in `m4` before A/V Epoch 2 cutover and
  Voice Epoch 5 staging, because all four sit on the Epoch 2/5 `tcp-bloat` and
  `hls-tcp` hot path (rejected: deferring until after Epoch 2 rehearsal, which
  would measure `tcp-bloat` with a leaked sink and biased `scored_bytes`).
- ✅ Extract `_CROSS_TRAFFIC_SENDER` and `_CROSS_TRAFFIC_SINK` from raw string
  literals in `runner/cross_traffic.py:83-185` into an importable Python helper
  module so linting, type-checking, and direct unit tests cover EOF handling
  and multi-flow multiplexing (rejected: patching inline string literals).
- ✅ Order the sender rewrite after the in-progress `#344` Cubic trough
  calibration quest (`quest/m3/ground-cross-traffic-trough-test` branch) and
  re-measure that trough after the rewrite, because changing sender
  multiplexing can stale its measured floor.
- ✅ Decided 2027-01-01 (maintainer, `/quest-plan` vision backlog audit): merge
  former `quest/m4/simplify-cross-traffic-trough-test.md` (`[XS]`) directly
  into this quest so `runner/test_cross_traffic_helpers.py` (`TroughTracker`)
  is simplified/inlined and `[tests.cross-traffic]`'s ~60 s wall-clock runtime
  is trimmed immediately against the re-measured Cubic behavior in one PR
  instead of churning the same files across two quests.

Implementation steps:

- **Fix `CrossTraffic` lifecycle, EOF spin, multi-flow HoL blocking, and
  post-stop peak backlog**:
  - Extract `_CROSS_TRAFFIC_SENDER` and `_CROSS_TRAFFIC_SINK` into an
    importable module (`runner/cross_traffic_worker.py` or subcommands of
    `python3 -m runner.cross_traffic`).
  - In `CrossTraffic.start_sender()` (`runner/cross_traffic.py:220-234`), when
    `self.sink` was previously started via `bind(scheduled_stop_ms=None)` (as in
    `runner/transport.py:501,566`), send the `"stop ..."` edge to
    `self.sink.stdin` (or call `schedule_stop()`), and ensure `stop()` always
    verifies clean sink exit rather than leaking an unstoppable sink until
    namespace teardown.
  - Fix stdin EOF handling in both sender and sink loops: when `readline()`
    returns `""`, unregister/stop selecting `sys.stdin` instead of busy-spinning
    at 100% CPU.
  - Fix multi-flow (`flows > 1`) sender multiplexing: wait on `select` across
    all active `sockets` (plus `sys.stdin`) rather than blocking on a single
    writable-stalled socket and starving peer flows.
  - In `CrossTraffic.sample()` (`runner/cross_traffic.py:271-286`), stop
    updating `peak_backlog_bytes` once `at_ms > self.scheduled_stop_ms` so
    post-stop media backlog during the remaining scored window cannot satisfy
    the cross-traffic peak-backlog floor.
- **Fix `transport.py` cross-traffic `scored()` misattribution and non-atomic
  `reading()`**:
  - In `runner/transport.py:354-381` (`scored()`), stop adding shared FIFO
    `qdiscs[0]["backlog"]` (which mixes media + TCP Cubic bytes) to
    `media_delivered`. Measure media-only scored bytes from the port-filtered
    media counters and account for media queued at both score boundaries. The
    accounting must retain media that was queued at the start and drains during
    the score, exclude TCP Cubic bytes, and avoid spuriously failing
    `delivered - offered > netns.FRAME`. Prove the boundary accounting against
    a synthetic ground-truth oracle with warmup backlog, healthy queued media,
    late TCP drain, and no-media cases, and require healthy captures to pass.
  - In `runner/transport.py:456-482` (`reading(start, cross=True)`), eliminate
    direction-order bias between `veth-a` (`up`) and `veth-b` (`down`) across
    separate `tc` IPC calls (sampling egress/ingress in the order that cannot
    double-count draining packets at `start=False` or drop in-flight packets at
    `start=True` for both `up` and `down` impaired directions).
- **Fix `FlowObserver` per-packet `ss` storm on closed TCP flows**:
  - In `runner/flows.py:150-152`, stop spawning two `ss` subprocesses
    (`established()` + `established(self.namespace)`) on *every* subsequent
    packet of a closed or unestablished TCP tuple (e.g., cache/throttle or
    record TCP handshake/FIN state directly from packet headers / one-shot
    lookup per flow) so short-lived `hls-tcp` or reset WebSocket flows cannot
    stall `AF_PACKET` draining and overflow `SO_RCVBUF`.
- **Fix `netns.py` duration validation and `doctor.py` prerequisite parity**:
  - In `runner/netns.py:272-303`, reject `NaN`, `inf`, and negative values in
    `duration()` and `delay()`, and validate `batch["window"]` in `slot()` with
    `duration()`.
  - In `runner/doctor.py:67-125`, add the four hard checks already enforced by
    `runner/netns.py:check_support()`: `ip_local_port_range` vs ports
    `19231`/`19232`, `cubic` in `tcp_available_congestion_control`,
    `tc filter add flower help` (`flower` + `dst_port`), and
    `unshare --pid --fork --kill-child --mount-proc`.
- **Mechanical proofs & live oracles**:
  - Add a live end-to-end test in `runner/test_cross_traffic.py` exercising
    `transport.supervise()` with `cross_traffic` (`bind()` + `start_sender()` +
    `reading()` + `scored()` + clean sink exit), plus a `flows > 1` test and
    EOF-no-spin unit test for the extracted worker module.
  - Extend `runner/test_netem_oracle.py` with a live concurrent media + TCP
    cross-traffic oracle covering `cross=True`, both `up` and `down`
    directions, with and without `pre_fill`.
  - Add a rapid-close TCP flow test for `FlowObserver` verifying no `ss` storm
    or dropped `AF_PACKET` frames.
  - Re-measure Linux Cubic fill time and post-startup trough after the sender
    rewrite and update the calibration table in
    [Stage Voice Epoch 5 competing-TCP bufferbloat scenarios](/quest/m6/voice-epoch-5-bufferbloat.md)
    if any numbers shift.
  - Using that re-measured Linux Cubic behavior, simplify or inline the
    standalone `runner/test_cross_traffic_helpers.py` (`TroughTracker`) state
    machine into `runner/test_cross_traffic.py` (removing
    `runner/test_cross_traffic_helpers.py` from `quest.toml` if deleted) and
    trim unnecessary wall-clock runtime in `[tests.cross-traffic]` (currently
    ~60 s) while **keeping `[tests.cross-traffic]` in `phase = "fast"`** (so
    concurrent `build-live` compilation never starves real-time backlog
    sampling and reintroduces `#344` trough flakes) and strictly preserving
    fill-floor arming (`>= 0.8 * queue`), startup-recovery exclusion
    (`TCPLostRetransmit`), post-startup occupancy floors (`>= 200,000` B at
    4 Mbit/s and `>= 75,000` B at 1 Mbit/s), and stop-edge sample exclusion;
    verify at least 5 consecutive passes of
    `python3 -m unittest -v runner.test_cross_traffic`.
- Run `just check` and `just ci`.

## Hosts

- linux - live two-netns `tc netem`, `CrossTraffic`, and `FlowObserver` tests run on Linux

## Related

- [Verify Epoch 2 HLS, QMux WebSocket, latency budgets, and TCP bufferbloat](/quest/m4/verify-epoch-2-hls-ws-and-bundle.md) - consumes `tcp-bloat` accounting in Epoch 2 rehearsal
- [Add LL-HLS and classic HLS playback arms](/quest/m4/hls-and-ll-hls-arms.md) - exercises short-lived `hls-tcp` connections in `FlowObserver`
- [Stage Voice Epoch 5 competing-TCP bufferbloat scenarios](/quest/m6/voice-epoch-5-bufferbloat.md) - relies on `pre_fill` and `CrossTraffic` lifecycle
- [Harden capture, resume, and publish verification parity and anti-tamper evidence binding](/quest/m3/harden-runner-publish-verification-parity.md) - sibling verification binding for `cross_traffic` receipts
- [moq-dev/bench#344](https://github.com/moq-dev/bench/issues/344) - separate Cubic backlog trough floor calibration issue

## Required

- [Verify and cut over to Voice Epoch 4](/quest/m3/verify-voice-epoch-4.md) - freezes runner and cross-traffic inputs until the rehearsed Epoch 4 cutover completes
