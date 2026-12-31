# [S] Ground cross-traffic Cubic trough test in post-fill steady state

## Goal

Empirically verify the Linux `>= 6.13` TCP Cubic backlog series on the
4 Mbit/s / 1 s and 1 Mbit/s / 1.5 s `tbf` queues and fix
`runner/test_cross_traffic.py` to measure the steady-state post-fill trough
(strictly after fill/peak and before the stop edge) against a mathematically
and empirically grounded floor without weakening the `>= 200,000`-byte
occupancy guarantee.

## Plan

Decided 2026-12-31 (orchestrator, `/quest-import` triage of `#344`):

- ✅ Track as a Linux-hosted `[S]` quest in `m3` that captures real Linux
  `>= 6.13` backlog traces before editing `runner/test_cross_traffic.py`
  (rejected: shipping an inline fix without a Linux trace, since macOS cannot
  verify Linux `>= 6.13` HyStart / post-fill Cubic behavior and `#344`
  explicitly requires deriving Cubic's real trough before changing anything).
- ✅ Keep the `>= 200,000`-byte occupancy guarantee intact rather than lowering
  the threshold to `190,000` or `132 * 1514` (`199,848` B) (rejected: lowering
  the floor masks a zero-hysteresis mid-ramp measurement bug and weakens queue
  occupancy verification).
- ✅ Place in `m3` ahead of `m4` feature work instead of folding into
  [Stage Voice Epoch 5 competing-TCP bufferbloat scenarios](/quest/m5/voice-epoch-5-bufferbloat.md),
  because `[tests.cross-traffic]` flakes `just ci` on `main` today while `m5`
  is gated behind Voice Epoch 4 cutover (rejected: defer to `m5`).

Root-cause math, code citations, and empirical catches:

- **Queue geometry** (`runner/netns.py:24-26,251-252,304-308,352-359,391-416`):
  `gso_max_segs 1` with `ETHERNET = 14`, `FRAME = 1514` B, and
  `tbf rate 4000000bit burst 1514 limit 500000` holds at most
  `floor(500,000 / 1,514) = 330` packets (`499,620` B).
- **Exact byte match to `#344`**: `200,000 / 1,514 = 132.1004` packets, so
  `132 * 1,514 = 199,848` B (the exact failed trough observed in `#344`) vs.
  `133 * 1,514 = 201,362` B.
- **Expected post-fill Cubic trough**: with Linux Cubic (`beta = 717 / 1024`),
  a single tail-drop reduction from 330 packets lands at
  `floor(330 * 717 / 1024) = 231` packets = `349,734` B (`69.95%` of
  `500,000` B); a double-loss event lands at `161` packets = `243,754` B
  (`48.75%`); even Reno (`1/2`) lands at `165` packets = `249,810` B
  (`49.96%`).
- **Primary bug — zero-hysteresis mid-ramp arming**
  (`runner/test_cross_traffic.py:93-101`):
  `test_cubic_fills_a_byte_bounded_fifo` arms `trough` immediately on the first
  sample with `backlog >= 0.4 * queue` (`133` pkts = `201,362` B), before
  reaching the `0.8 * queue` (`400,000` B) fill peak—unlike the sibling
  downlink test at `runner/test_cross_traffic.py:139-155`, which waits for a
  5 s `anchor`. During that ramp, any 1-packet (`1,514` B) wobble (drain
  `3.028 ms/pkt`, delayed ACK `6.056 ms`, sender `select(..., .01)` at
  `runner/cross_traffic.py:126`) drops `133 -> 132` packets = `199,848` B and
  fails `:119`.
- **Secondary bug — stop-edge sampling race**
  (`runner/test_cross_traffic.py:93-101`, `:150-155`): `while netns.now() < stop:`
  (and `< traffic.scheduled_stop_ms`) checks the clock before calling
  `up.counters()` / `down.counters()` without discarding readings whose
  post-read timestamp has already reached `stop`, letting a post-stop drain
  sample leak into `trough`.
- **Empirical catch to verify on Linux**: with `delay = "0ms"`, Linux Cubic
  HyStart can exit slow start early (~16–40 pkts) and ramp slowly
  (`W_0 + 0.4 * t^3` hits `0.8 * 330` around `8.5 s` and `330` around `9.2 s`).
  The Linux trace must verify whether a 10 s run completes a real post-fill
  loss cycle before `stop`—and extend the window or pre-fill if needed so
  `trough` genuinely measures a post-fill Cubic sawtooth trough rather than an
  un-dropped ramp.

Implementation steps:

1. **Capture empirical Linux `>= 6.13` backlog traces**: record timestamped
   `tbf` backlog and drop series across repeated runs on both the
   4 Mbit/s / 1 s (`500,000` B) and 1 Mbit/s / 1.5 s (`187,500` B) queues to
   quantify HyStart exit, fill time, and post-fill Cubic sawtooth trough
   (these measurements also directly inform `min_start_backlog_ratio` in
   [Stage Voice Epoch 5 competing-TCP bufferbloat scenarios](/quest/m5/voice-epoch-5-bufferbloat.md)).
2. **Fix steady-state trough and stop-edge sampling via one shared helper**
   (`runner/test_cross_traffic.py`): extract a small shared trough-tracking
   helper that both `in_netns` embedded scripts
   (`test_cubic_fills_a_byte_bounded_fifo` and
   `test_downlink_cubic_uses_the_peer_namespace`) import directly so the
   embedded scripts cannot drift from unit tests. Have the helper arm `trough`
   only after reaching fill/peak, discard any sample whose post-read timestamp
   reached `stop`, and require observing at least one `tbf` drop plus
   subsequent post-drop samples before `stop` (preventing a vacuous pass where
   `trough` stays at its initial `queue` value or records only one near-peak
   sample). Adjust the run window or pre-fill if the Linux trace shows 10 s
   does not reliably complete a post-fill Cubic loss cycle, while keeping the
   `>= 200,000`-byte occupancy guarantee intact.
3. **Add deterministic unit tests** (`runner/test_cross_traffic.py`): unit-test
   that exact shared helper without Linux netns, covering ramp-boundary
   hysteresis, post-fill trough windowing, vacuous-pass rejection (no drop / no
   post-drop sample), and stop-edge sample exclusion.
4. **Verify on Linux and record durable calibration data**: run at least 10
   consecutive Linux `in_netns` `runner.test_cross_traffic` passes plus
   `just check` and `just ci`, and record the measured Linux `>= 6.13` fill
   times and post-fill Cubic troughs (for both `4 Mbit/s / 1 s` and
   `1 Mbit/s / 1.5 s` queues) directly in
   [Stage Voice Epoch 5 competing-TCP bufferbloat scenarios](/quest/m5/voice-epoch-5-bufferbloat.md)
   so those measurements survive deletion of this quest.

## Hosts

- linux - empirical Linux `>= 6.13` `tbf` + TCP Cubic traces and live `in_netns` cross-traffic tests run on Linux

## Closes

- [moq-dev/bench#344](https://github.com/moq-dev/bench/issues/344) - cross-traffic test narrowly misses its 200,000-byte backlog floor

## Related

- [Stage Voice Epoch 5 competing-TCP bufferbloat scenarios](/quest/m5/voice-epoch-5-bufferbloat.md) - empirical post-fill Cubic trough directly informs `min_start_backlog_ratio`
