# [S] Record timestamped rendition-switch and stall diagnostics in moq-js adapter.json

## Goal

Record bounded, timestamped rendition-switch, stall, and connection-state
diagnostic events plus a 1 Hz receiver telemetry series under `player` in
`adapters/moq-js-relay/page.js` (shared by `moq-js-relay`, `moq-js-direct`, and
`moq-js-ws`) strictly via public `@moq/watch`, `@moq/publish`, and `@moq/net`
signals (`AGENTS.md` Rule 8 compliant), so complete mid-call stalls like
`moq-js-relay/livetok-parity/bw-drop/receiver/2` (25 s of 0 B/s on a live
WebTransport session,
[moq-dev/moq#15158](https://github.com/moq-dev/moq/issues/15158)) leave an
actionable event timeline in `adapter.json` without flooding Clean gate
rejection logs.

## Plan

Decided 2027-01-01 (agent, `/quest-plan` from A/V Epoch 1 diagnostic analysis of
run `2026-12-29T2219Z-588435b`):

- ✅ Observe only public `@moq/watch` / `@moq/publish` / `@moq/net` signals
  (`player.video.source.out.config`, `player.video.out.stats`,
  `player.audio.out.stats`, `player.sync.out.delay`, `connection.status`,
  `connection.probe`, `connection.sample`) — zero private symbols, monkey
  patches, or console scraping (`AGENTS.md` Rule 8).
- ✅ Nest both `events` and the 1 Hz `series` inside `player`
  (`player.events`, `player.series`), which `adapters/moq-js-relay/browser.py::received()`
  already forwards to `adapter.json` and which stays within `RECEIVER_FIELDS`
  in `runner/transport.py` without changing `run.json` schema `14`.
- ✅ Use a bounded **most-recent ring buffer** (keeping the latest 256 events
  plus `dropped` count, with a dedicated slot cap for high-frequency `delay`
  updates so warmup jitter never evicts late-run `status`, `error`, `stall`, or
  `rendition` events) rather than keeping only the first 256 events (rejected:
  head-only truncation, which can fill during the 30 s warmup before a late
  `bw-drop` stall occurs).
- ✅ Update `rejection()` in `runner/__main__.py` to print only aggregate
  `player.video` and `player.audio` counters so Clean gate failure logs remain
  one-line readable instead of dumping `player.events` and `player.series`.

Implementation steps:

- **Adapter (`adapters/moq-js-relay/page.js`, `adapters/moq-js-relay/evidence.py`, `adapters/moq-js-relay/test_evidence.py`)**:
  - Subscribe to public `@moq/watch` and `@moq/net` signals in `window.watch` to
    record timestamped (monotonic ms relative to `origin_ms`) events into
    `player.events` (ring buffer of latest 256 events + `dropped` count, with
    high-frequency `delay` steps bounded separately so `status`, `error`,
    `rendition`, and `stall` events are never crowded out):
    - active video/audio rendition config changes (track name, width, height,
      codec),
    - stall count / audio underrun increments and `delay_ms` step changes,
    - `connection.status` transitions and any non-fatal error signals.
  - Sample a lightweight 1 Hz receiver telemetry series under `player.series`
    (`at_ms`, `delay_ms`, `video.frames`, `video.late`, `video.stalls`,
    `audio.frames`, `audio.underruns`, `probe.rtt`, `sample.estimatedReceiveRate`
    / `estimatedSendRate` when exposed) mirroring the existing 1 Hz publisher
    `reports` array.
  - Validate the ring-buffer eviction behavior and `player.events` /
    `player.series` shapes in `adapters/moq-js-relay/test_evidence.py`, and
    verify `adapters/test_integrity_lint.py` passes cleanly with zero Rule 8
    allowlist additions.
- **Runner (`runner/__main__.py`, `runner/test_runner.py`)**:
  - Narrow `rejection()`'s `player` log summary in `runner/__main__.py` to print
    only aggregate `player.video` / `player.audio` counters (omitting
    `player.events` and `player.series`), with a unit test in
    `runner/test_runner.py`.
- Run `just check`.

## Required

- [Verify and cut over to Voice Epoch 4](/quest/m3/verify-voice-epoch-4.md) - freezes `runner/__main__.py` and shared adapter inputs until the rehearsed Epoch 4 cutover completes

## Related

- [Retire MoQ RUST_LOG regex scrapers onto structured CLI and relay telemetry](/quest/m8/retire-moq-rust-log-scraping.md) - parallel structured telemetry improvement on the native MoQ adapters
- [moq-dev/moq#15158](https://github.com/moq-dev/moq/issues/15158) - 25-second mid-call WebTransport stall on `moq-js-relay/bw-drop/receiver/2`
