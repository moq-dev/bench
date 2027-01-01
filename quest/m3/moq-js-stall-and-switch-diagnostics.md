# [S] Record timestamped rendition-switch and stall diagnostics in moq-js adapter.json

## Goal

Record bounded, timestamped rendition-switch, stall, and connection-state
diagnostic events in `adapters/moq-js-relay/page.js` (shared by `moq-js-relay`,
`moq-js-direct`, and `moq-js-ws`) strictly via public `@moq/watch`,
`@moq/publish`, and `@moq/net` signals (`AGENTS.md` Rule 8 compliant), so
complete mid-call stalls like `moq-js-relay/livetok-parity/bw-drop/receiver/2`
(25 s of 0 B/s on a live WebTransport session,
[moq-dev/moq#15158](https://github.com/moq-dev/moq/issues/15158)) leave an
actionable event timeline in `adapter.json` instead of only aggregate stall
counts.

## Plan

Decided 2027-01-01 (agent, `/quest-plan` from A/V Epoch 1 diagnostic analysis of
run `2026-12-29T2219Z-588435b`):

- ✅ Observe only public `@moq/watch` / `@moq/publish` / `@moq/net` signals
  (`player.video.source.out.config`, `player.video.out.stats`,
  `player.audio.out.stats`, `player.sync.out.delay`, `connection.status`,
  `connection.probe`, `connection.sample`) — zero private symbols, monkey
  patches, or console scraping (`AGENTS.md` Rule 8).
- ✅ Cap the recorded event log (e.g. first 256 events plus dropped count) and
  keep it inside per-seed `adapter.json` (`player.events` and periodic 1 s
  receiver snapshots) so `run.json` schema `14` stays untouched and bundle sizes
  stay bounded (rejected: dumping per-frame JS logs into `adapter.json`).

Implementation steps:

- **Adapter (`adapters/moq-js-relay/page.js`, `adapters/moq-js-relay/evidence.py`)**:
  - Subscribe to public `@moq/watch` and `@moq/net` signals in `window.watch` to
    record timestamped (monotonic ms relative to `origin_ms`) events for:
    - active video/audio rendition config changes (track name, width, height,
      codec),
    - stall count / audio underrun increments and `delay_ms` step changes,
    - `connection.status` transitions and any non-fatal error signals.
  - Sample a lightweight 1 Hz receiver telemetry series (`at_ms`, `delay_ms`,
    `video.frames`, `video.late`, `video.stalls`, `audio.frames`,
    `audio.underruns`, `probe.rtt`, `sample.estimatedReceiveRate` /
    `estimatedSendRate` when exposed) mirroring the existing 1 Hz publisher
    `reports` array.
  - Validate the new `player.events` / `receiver_reports` shape in
    `adapters/moq-js-relay/test_evidence.py` and verify `adapters/test_integrity_lint.py`
    passes cleanly with zero Rule 8 allowlist additions.
- Run `just check`.

## Related

- [Retire MoQ RUST_LOG regex scrapers onto structured CLI and relay telemetry](/quest/m4/retire-moq-rust-log-scraping.md) - parallel structured telemetry improvement on the native MoQ adapters
- [moq-dev/moq#15158](https://github.com/moq-dev/moq/issues/15158) - 25-second mid-call WebTransport stall on `moq-js-relay/bw-drop/receiver/2`
