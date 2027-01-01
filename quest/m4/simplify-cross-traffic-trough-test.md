# [XS] Simplify cross-traffic trough helper and cut gate test runtime

## Goal

After the competing-TCP sender rewrite lands in
[Fix cross-traffic accounting, sink lifecycle, and FlowObserver TCP scaling](/quest/m4/fix-cross-traffic-accounting-and-flow-observer.md)
and re-calibrates the Cubic trough, simplify or inline the standalone
`runner/test_cross_traffic_helpers.py` (`TroughTracker`) state machine and
reduce `[tests.cross-traffic]` live wall-clock runtime (currently ~60 s in
`quest.toml`'s `phase = "fast"`) without weakening queue-fill,
startup-recovery exclusion, post-startup occupancy, or stop-edge sample
exclusion guarantees.

## Plan

Decided 2027-01-01 (maintainer, `/quest-plan` from 24h PR audit of `#349`;
refined after round-1 review):

- ✅ Defer simplifying `runner/test_cross_traffic_helpers.py` and tightening
  `[tests.cross-traffic]` runtime until after
  [Fix cross-traffic accounting, sink lifecycle, and FlowObserver TCP scaling](/quest/m4/fix-cross-traffic-accounting-and-flow-observer.md)
  rewrites the sender loop and updates the Linux Cubic calibration table in
  `quest/m5/voice-epoch-5-bufferbloat.md` (since multi-flow multiplexing can
  shift Cubic timing) rather than churning the helper twice (rejected: leaving
  the 79-line standalone helper and 60 s `phase = "fast"` live wall-clock time
  permanent; rewriting before the sender fix lands).

Implementation steps:

- **Simplify `TroughTracker` & fold out the standalone helper file**:
  - Using the re-measured Linux Cubic behavior from
    [Fix cross-traffic accounting, sink lifecycle, and FlowObserver TCP scaling](/quest/m4/fix-cross-traffic-accounting-and-flow-observer.md),
    replace `runner/test_cross_traffic_helpers.py`'s multi-threshold state
    machine (`FALL_RATIO`, `TURN_BYTES`, `1.5 * queue_ms` quiet gap) with the
    minimal helper needed (inlined into `runner/test_cross_traffic.py` if
    possible, removing `runner/test_cross_traffic_helpers.py` from `quest.toml`
    when deleted), strictly preserving:
    - fill-floor arming (`>= 0.8 * queue`),
    - startup-recovery exclusion (so the 1 Mbit/s `TCPLostRetransmit` startup
      drain documented in `quest/m5/voice-epoch-5-bufferbloat.md` cannot
      re-introduce `#344` flakes),
    - post-startup occupancy floors (`>= 200,000` B at 4 Mbit/s and
      `>= 75,000` B at 1 Mbit/s), and
    - stop-edge sample exclusion.
  - Trim unnecessary wall-clock duration in `LiveCrossTraffic` tests while
    keeping `[tests.cross-traffic]` inside `phase = "fast"` (so real-time
    backlog sampling is never starved by concurrent `build-live` compilation).
- **Verify on Linux**:
  - Run at least 5 consecutive passes of `python3 -m unittest -v runner.test_cross_traffic`,
    plus `just check` and `just ci`.

## Hosts

- linux - live two-netns `tbf` + TCP Cubic tests and timing checks run on Linux

## Required

- [Fix cross-traffic accounting, sink lifecycle, and FlowObserver TCP scaling](/quest/m4/fix-cross-traffic-accounting-and-flow-observer.md) - rewrites the cross-traffic sender loop and re-calibrates Cubic timing first

## Related

- [Stage Voice Epoch 5 competing-TCP bufferbloat scenarios](/quest/m5/voice-epoch-5-bufferbloat.md) - holds the empirical Linux Cubic calibration table informed by these tests
