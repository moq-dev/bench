# [S] Add A/V Epoch 2 competing-TCP bufferbloat scenario (tcp-bloat)

## Goal

Add the `tcp-bloat` competing-TCP bufferbloat scenario (4 Mbps / 1 s
byte-bounded FIFO queue, 20 ms each way, with runner-owned bulk TCP Cubic
cross-traffic active from 10 s to 25 s after warmup) to staged A/V Epoch 2
(`profiles/epoch-2/`), wire media-only byte-floor accounting and recovery-time
grading across all Epoch 2 A/V rows (v1 WebRTC/MoQ plus Epoch 2 playback arms),
and verify live Linux captures without altering immutable Epoch 1.

## Plan

Decided 2026-12-29 (maintainer, `/quest-plan`):

- ✅ Add 1 lean competing-TCP A/V scenario (`tcp-bloat`: 4 Mbps / 1 s FIFO
  queue + competing TCP Cubic, ~15 cells / ~45 min on 8 cores) bundled into
  staged A/V Epoch 2 (`quest/m4/`) rather than deferring to Epoch 3 or adding a
  second deeper A/V TCP bloat scenario (rejected: defer to Epoch 3; add both
  1 s and 2 s A/V TCP bloat scenarios).

Implementation steps:

- **Declare `tcp-bloat` in `profiles/epoch-2/`** (leaving `profiles/epoch-1/`
  immutable):
  - Add `[scenarios.tcp-bloat]` under `group = "bufferbloat"` in
    `profiles/epoch-2/scenarios.toml` with `duration_s = 35` in
    `profiles/epoch-2/policy.toml`:
    - 20 ms propagation delay each way, constant 4 Mbps rate behind a 1 s
      byte-bounded `tbf` FIFO queue (`burst = 1500`, `queue = "1s"`), and
      `cross_traffic = { protocol = "tcp", cc = "cubic", start = "10s", stop = "25s", flows = <calibrated>, min_peak_backlog_ratio = 0.8 }`
      on the media direction. Calibrate `flows` (and confirm whether `10s..25s`
      needs `flows > 1` or a longer active window before Epoch 2 locks)
      directly against live Linux Cubic + HyStart measurements from
      [Add shared runner-owned competing-TCP cross-traffic to runner/netns.py](/quest/m4/netns-competing-tcp-cross-traffic.md)
      so the 1 s FIFO queue reliably reaches `>= 80%` fill well before `stop`
      rather than spending most of the window in Cubic's post-HyStart ramp.
    - Let `Cell.profile_data()` mirror `cross_traffic` alongside `rate` when
      swapping `sender` vs. `receiver` modes, so `sender` tests uplink media
      against a competing TCP Cubic upload and `receiver` tests downlink media
      against a competing TCP Cubic download.
  - Include `"tcp-bloat"` in the receiver-only `playback-relay` scenario list in
    `runner/matrix.py` (or `profiles/epoch-2/policy.toml`) so `moq-js-ws`,
    `hls-ll`, and `hls-classic` run `tcp-bloat` alongside the 7 v1 rows (15
    cells total) regardless of landing order between this quest and the
    playback-arm quests.
- **Wire cross-traffic supervision, verification, and recovery grading**:
  - In `runner/transport.py`, schedule `cross_traffic` on `PhaseSupervisor` via
    [Add shared runner-owned competing-TCP cross-traffic to runner/netns.py](/quest/m4/netns-competing-tcp-cross-traffic.md),
    compute `encoded_bytes` anti-bypass `>= 50%` floors and `scored()` media
    rates (`link.bitrate_bps`, `link.offered_bitrate_bps`) strictly from
    media-only `clsact` counters (`AGENTS.md` Rule 2), keep combined FIFO
    `backlog` and `drops` in `wire_series.jsonl`, and verify `cross_traffic`
    evidence (`delivered_bytes > 0`, `peak_backlog_bytes >= 0.8 * queue_bytes`,
    on-schedule start/stop) in `impairment.report.json`.
  - Extend `Cell.dynamic` (`runner/matrix.py`) and `grader/` recovery logic
    (`video.recovery.time_to_720p_ms`, `video.recovery.time_to_latency_ms`) so
    scenarios with a `[start, stop]` `cross_traffic` window measure recovery
    from `stop` (`25s`) against the pre-bloat `[0, 10s]` baseline, matching
    `av-bloat`'s timeline.
- **Publish & site presentation** (`publish/`, `site/`):
  - Add `tcp-bloat` metadata to `profiles/av/schema.toml` / `publish/catalog.json`,
    `publish/run.py`, and `publish/synthetic.py`, exposing the link's
    `cross_traffic` spec cleanly in `run.json`.
  - Update `site/src/lib/views.ts` (`facts()`) and `site/src/components/` so
    `tcp-bloat` displays concise link facts (e.g. `4 Mbps`, `1 s queue`,
    `20 ms each way`, `competing TCP Cubic 10–25 s`) neutrally (`AGENTS.md`
    Rules 6–7) without affecting retained Epoch 1 pages.
- **Tests & live validation**:
  - Add unit tests in `runner/test_runner.py`, `grader/`, `publish/test_publish.py`,
    and `site/test/` covering `tcp-bloat` mirroring, media-only byte floors,
    cross-traffic recovery grading, and Epoch 2 site rendering.
  - Run live Linux `tc netem` captures (`--epoch 2`, seed 1) of `tcp-bloat` for
    `moq-native-direct`, `moq-js-relay`, and `webrtc-chrome-p2p`, verifying
    positive cross-traffic delivery, `peak_backlog_bytes >= 0.8 * queue_bytes`,
    clean media-only anti-bypass checks, and valid recovery metrics.
  - Run `just check` and `just ci`.

## Required

- [Epoch 2 TCP playback and anti-bypass plumbing](/quest/m4/epoch-2-tcp-playback-plumbing.md) - stages `profiles/epoch-2/` and Epoch 2 runner/site support
- [Add shared runner-owned competing-TCP cross-traffic to runner/netns.py](/quest/m4/netns-competing-tcp-cross-traffic.md) - provides the TCP Cubic generator and media-only `clsact` counters

## Hosts

- linux - live two-netns netem competing-TCP A/V captures run on Linux

## Related

- [Add MoQ JS QMux WebSocket playback arm](/quest/m4/moq-js-qmux-websocket-arm.md) - also runs `tcp-bloat` via the `playback-relay` scenario list
- [Add LL-HLS and classic HLS playback arms](/quest/m4/hls-and-ll-hls-arms.md) - also runs `tcp-bloat` via the `playback-relay` scenario list
- [Verify Epoch 2 HLS, QMux WebSocket, latency budgets, and TCP bufferbloat](/quest/m4/verify-epoch-2-hls-ws-and-bundle.md) - unified Epoch 2 rehearsal and cutover
