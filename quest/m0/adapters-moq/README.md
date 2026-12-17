# [XS] Verify all 4 v1 MoQ adapters end-to-end

## Goal

Confirm all 4 v1 MoQ rows (JS Relay, JS Direct browser↔server, Native Direct,
Native Relay) pass the Clean baseline gate, verified `adapter.json` (H.264 +
Opus, `quic`/`webtransport`, zero silent WebSocket fallback, `moq` git SHA),
and a smoke sweep through `runner/` across both Bufferbloat and LiveTok-parity
profiles, filing upstream `moq-dev/moq` issues for any genuine MoQ gaps
uncovered.

## Plan

Once both child MoQ adapter quests land, run a smoke sweep across all 4 MoQ
rows through `runner/`, confirming anti-bypass checks, layer attribution
(shaper vs transport vs encoder vs playout), and valid side-by-side MP4s. Any
real MoQ performance/adaptation/sync gap uncovered is filed as an issue on
`moq-dev/moq` (never hidden by tweaking profiles or adapters).

## Closes

- [moq-dev/bench#4](https://github.com/moq-dev/bench/issues/4)
