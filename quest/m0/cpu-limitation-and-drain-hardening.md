# [S] Enforce WebRTC CPU-limitation gates and widen browser drain tail

## Goal

Prevent software H.264 encoder CPU starvation from masquerading as network
degradation on WebRTC rows by exposing and gating
`quality_limitation_durations.cpu`, and widen the uniform browser A/V playout
drain window so deep-queue scenarios never silently truncate their tails.

## Plan

Decided 2026-12-25 (maintainer, `/quest-plan`):

- ✅ Gate WebRTC software-encode CPU limitation by voiding Clean on any
  `cpu > 0` and impaired captures on `cpu_limited_pct > 2%` of total call
  duration, while always publishing `cpu_limited_pct` in `adapter.json` and
  `run.json` (rejected: void every cell on any `cpu > 0`; report-only without
  voiding).
- ✅ Gate the A/V epoch-1 launch on this hardening so published results prove
  zero software-encode CPU throttling and full deep-queue tail capture.

Implementation steps:

1. **Expose `quality_limitation_durations` across all WebRTC A/V senders**:
   - Update `adapters/chromium/webrtc-stats.mjs` so single-layer senders
     (`webrtc-chrome-p2p`) emit `quality_limitation_reason` and
     `quality_limitation_durations` (`bandwidth`, `cpu`, `none`, `other`) in
     the sender manifest alongside the existing per-layer simulcast stats on
     `webrtc-livekit-sfu` and `webrtc-mediasoup-sfu`.
   - Compute `cpu_limited_pct` as the maximum across active sending video
     layers of `100 * cpu / (bandwidth + cpu + none + other)` (0.0 when all
     durations are zero) and emit it in `adapter.json`.

2. **Enforce CPU-limitation gates in `runner/`**:
   - In `runner/simulcast.py` and `runner/transport.py:verify()`, validate the
     observed `quality_limitation_durations` for every `webrtc-udp` row
     (P2P and SFU alike).
   - Fail verification (voiding the capture) if `cell.scenario == "clean"` and
     any video layer has `quality_limitation_durations["cpu"] > 0`, or on any
     impaired scenario if `cpu_limited_pct > 2.0`.
   - Propagate `cpu_limited_pct` as an optional field on `seed` in
     `publish/run.py`, `publish/synthetic.py`, `site/src/lib/data.ts`, and cell
     evidence facts in `site/src/pages/[suite]/[scenario]/[mode]/[adapter].astro`.

3. **Widen uniform browser drain tail from 6 s to 10 s**:
   - Raise `TAIL_MS` from `6000` to `10000` in
     `adapters/webrtc-chrome-p2p/peer.js`, `adapters/webrtc-livekit-sfu/room.js`,
     `adapters/webrtc-mediasoup-sfu/peer.js`, and `adapters/moq-js-relay/page.js`,
     and raise `TAIL_S` from `6` to `10` in `adapters/moq-js-direct/run`.
   - Keep the value strictly uniform across every scenario so adapters never
     learn the active profile (`AGENTS.md` Rule 4) and stay well below
     `runner/transport.py`'s `DRAIN_MS = 20_000` ms ceiling.

4. **Verify**:
   - Add unit tests in `adapters/chromium/webrtc-stats.test.mjs`,
     `runner/test_simulcast.py`, `runner/test_runner.py` (testing Clean
     `cpu > 0` rejection, impaired `<= 2%` pass vs `> 2%` rejection, and
     `cpu_limited_pct` propagation), `publish/test_publish.py`, and
     `site/test/`.
   - Run `just check` and `just ci`.

## Hosts

- linux - runner verification and netem tests run on Linux

## Related

- [Publish the first A/V run and launch bench.moq.dev](/quest/m1/site-and-schedule.md) - gated on this hardening
- [Add p99 latency, post-step recovery metrics, and A/V link-rate series](/quest/m0/p99-recovery-and-link-series.md) - parallel pre-launch epoch-1 hardening
- [Add interactive side-by-side comparator, Methodology Cards, and cell repro receipts](/quest/m1/side-by-side-comparator-and-cards.md) - displays `cpu_limited_pct` on Methodology Cards
