# [XS] Simplify cross-traffic trough helper and cut gate test runtime

## Goal

After the competing-TCP sender rewrite lands in
[Fix cross-traffic accounting, sink lifecycle, and FlowObserver TCP scaling](/quest/m4/fix-cross-traffic-accounting-and-flow-observer.md)
and re-calibrates the Cubic trough, simplify or inline the standalone
`runner/test_cross_traffic_helpers.py` (`TroughTracker`) state machine and
reduce `[tests.cross-traffic]` live wall-clock runtime (currently ~60 s in
`quest.toml`'s `phase = "fast"`) without weakening queue-fill, post-fill
occupancy, or stop-edge sample exclusion guarantees.

## Plan

Decided 2027-01-01 (maintainer, `/quest-plan` from 24h PR audit of `#349`):

- ✅ Defer simplifying `runner/test_cross_traffic_helpers.py` and tightening
  `[tests.cross-traffic]` runtime until after
  [Fix cross-traffic accounting, sink lifecycle, and FlowObserver TCP scaling](/quest/m4/fix-cross-traffic-accounting-and-flow-observer.md)
  rewrites the sender loop (since multi-flow multiplexing changes the measured
  Cubic timing and trough anyway) rather than churning the helper twice
  (rejected: leaving the 79-line standalone helper and 60 s `phase = "fast"`
  live wall-clock time permanent; rewriting before the sender fix lands).

Implementation steps:

- **Re-check empirical Linux `tbf` + Cubic behavior after the sender rewrite**:
  - Verify whether the rewritten sender in `runner/cross_traffic.py` still
    exhibits the 1 Mbit/s `TCPLostRetransmit` startup drain documented in
    [Stage Voice Epoch 5 competing-TCP bufferbloat scenarios](/quest/m5/voice-epoch-5-bufferbloat.md),
    and update that calibration table if the numbers shift.
- **Simplify `TroughTracker` & fold out the standalone helper file**:
  - Replace `runner/test_cross_traffic_helpers.py`'s multi-threshold state
    machine (`FALL_RATIO`, `TURN_BYTES`, `1.5 * queue_ms` quiet gap) with the
    minimal post-fill / post-drop / pre-stop check needed by the rewritten
    sender (inlined into `runner/test_cross_traffic.py` or a small helper
    without adding a separate module to `quest.toml`), preserving the
    `>= 200,000`-byte (4 Mbit/s) and `>= 75,000`-byte (1 Mbit/s) occupancy
    guarantees and stop-edge exclusion.
  - Trim unnecessary wall-clock duration in `LiveCrossTraffic` tests (or move
    long steady-state multi-epoch cycles out of `phase = "fast"` if a 20 s+
    window remains strictly required on Linux `>= 6.13` Cubic) so `[tests.cross-traffic]`
    stays fast and reliable under `just ci`.
  - Remove `runner/test_cross_traffic_helpers.py` from `quest.toml` if the file
    is deleted.
- **Verify on Linux**:
  - Run at least 5 consecutive passes of `python3 -m unittest -v runner.test_cross_traffic`,
    plus `just check` and `just ci`.

## Hosts

- linux - live two-netns `tbf` + TCP Cubic tests and timing checks run on Linux

## Required

- [Fix cross-traffic accounting, sink lifecycle, and FlowObserver TCP scaling](/quest/m4/fix-cross-traffic-accounting-and-flow-observer.md) - rewrites the cross-traffic sender loop and re-calibrates Cubic timing first

## Related

- [Stage Voice Epoch 5 competing-TCP bufferbloat scenarios](/quest/m5/voice-epoch-5-bufferbloat.md) - holds the empirical Linux Cubic calibration table informed by these tests
