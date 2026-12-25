# [M] Eliminate supervisor fork stalls and adapter timing/port races

## Goal

Eliminate hot-loop subprocess forks during live netem steps, simultaneous-event
drift, single-frame `rAF` refresh outliers, Voice LiveKit port TOCTOU, and
cross-process `first_audio` polling lag across A/V and Voice captures while
preserving every anti-tamper invariant.

## Plan

Settled 2026-12-25 (delegated maintainer decision during `/quest-plan` review):

- ✅ Switch `refreshInterval()` in `adapters/chromium/media.mjs` from
  `Math.min` to `median` over the 30 `rAF` deltas, matching
  `playing_refresh_ms`. A single early-callback jitter outlier currently biases
  `scanout_ms` low or falsely voids captures in `runner/presentation.py`, while
  `median` is unbiased and strictly stricter than `Math.min` if the display
  throttles (rejected: keep `Math.min`; keep `Math.min` and re-measure on an
  outlier).

Implementation steps:

1. **Zero-fork live supervisor steps**:
   - In `runner/transport.py`, stop `snapshot()` from forking two
     `ip -j -s link show` processes (`runner/netns.py`) on every impairment
     step: read `veth-a` counters directly from `/sys/class/net/veth-a/statistics/`
     (and use a persistent reader or `/sys` in the peer namespace) alongside the
     open `tc -batch` shell. Change `if origin is not None and pending ...:` to
     a `while` loop so co-scheduled steps/readings never drift by 10 ms.
   - In `runner/voice/network.py`, cache the agent MAC read during `setup()` and
     replace `rotate()`'s 5-process `sh -ec` pipeline with direct `AF_NETLINK`
     (`RTM_DELADDR`/`RTM_NEWADDR`/`RTM_NEWNEIGH`) or a pre-opened persistent
     `ip -batch -` process.
   - In `runner/voice/network.py`, replace `_anchor_time()`'s 100 Hz full-file
     re-reads of `*.events.jsonl` with incremental file-offset reading, and fail
     with an explicit idle-link diagnostic error if `count <= last_phase_bytes`
     holds a blackout step back past `STEP_LATE_MS` instead of reporting a
     generic schedule miss.
2. **Browser refresh and clock-sync determinism**:
   - In `adapters/chromium/media.mjs`, change `refreshInterval()` from
     `Math.min` over 30 `rAF` deltas to `median` (reusing the existing `median`
     helper, matching `playing_refresh_ms`) so a single early-callback jitter
     outlier cannot bias `scanout_ms` or void a capture in
     `runner/presentation.py`.
   - Unify browser clock calibration across `adapters/chromium/driver.mjs`
     (`calibrate()`) and `adapters/chromium/media.mjs` (`monotonic()`) onto the
     lightweight `fetch('clock')` endpoint with brief backoff when a probe RTT
     exceeds 10 ms.
3. **Port TOCTOU, `first_audio` event emission, and socket matching**:
   - In `adapters/voice-webrtc-livekit/session.mjs`, replace `freePort()` TOCTOU
     with fixed netns ports (matching `adapters/webrtc-livekit-sfu/run`).
   - In `adapters/voice-moq-js/agent.ts` and `adapters/voice-moq-js/run`, emit
     `first_audio` directly from `agent.ts` to `--events-out` instead of
     polling `control_dir/reply` across processes every 2 ms.
   - In `adapters/chromium/driver.mjs` (`localHop`) and
     `adapters/moq-native/adapter.py` (`hop`), match the active socket by
     peer-confirmed endpoint when hedged dials or reconnects temporarily leave
     two UDP sockets open in the namespace.
4. **Verify**:
   - Add unit tests covering co-scheduled A/V events, zero-fork `snapshot()` and
     `rotate()`, and `refreshInterval()` single-outlier resilience.
   - Run `just check` and `just ci`.

## Hosts

- linux - two-netns supervisor and live adapter tests run on Linux

## Related

- [Add p99 latency, post-step recovery metrics, and A/V link-rate series](/quest/m0/p99-recovery-and-link-series.md) - also samples the open `tc -batch` pipe in `runner/transport.py` every 100 ms
- [Replace the 400 Hz schedstat profiler in runner/host.py with a 1 Hz monitor](/quest/m0/simplify-host-monitor.md) - tightens `STEP_LATE_MS` to 100 ms once the dedicated VM is online
- [Take MoQ publish origin from the publisher's actual start instant](/quest/m0/moq-publish-origin.md) - eliminates `moq-native` log-scraped origin drift
- [Lengthen live Voice synthetic replies and keep 1,000 ms step margin](/quest/m0/voice-live-impairment-margin.md) - widens live-suite blackout timing margin
