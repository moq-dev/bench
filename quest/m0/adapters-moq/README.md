# [XS] Verify all 4 v1 MoQ adapters end-to-end

## Goal

Confirm all 4 v1 MoQ rows (JS Relay, JS Direct browser↔server, Native Direct,
Native Relay) pass the uniform steady-state Clean baseline gate, first-class
startup metrics, verified `adapter.json` (H.264 + Opus, `quic`/`webtransport`,
zero silent WebSocket fallback, `moq` git SHA, runtime ABR catalog ladder),
and a smoke sweep through `runner/` over Linux two-netns `veth` + `tc netem`
across both Bufferbloat and LiveTok-parity profiles, filing upstream
`moq-dev/moq` issues for any genuine MoQ gaps uncovered.

## Plan

First bump `flake.lock`'s `moq` input past `48e03d09a7`
([moq-dev/moq#13878](https://github.com/moq-dev/moq/pull/13878), closing
[#13684](https://github.com/moq-dev/moq/issues/13684), which fixes the
`moq-js-direct` Clean `receiver` lip-sync skew) and re-record all three seeds.

Once the upgraded `m0` harness and all child MoQ adapter quests land, run a
smoke sweep across all 4 MoQ rows through `runner/`, confirming two-netns
`tc netem` anti-bypass checks (`impairment.report.json`), layer attribution
(impairment vs transport vs encoder vs playout), startup metrics, and valid
side-by-side MP4s. Any real MoQ performance/adaptation/sync gap uncovered is
filed as an issue on `moq-dev/moq` (never hidden by tweaking profiles or
adapters).

## Closes

- [moq-dev/bench#4](https://github.com/moq-dev/bench/issues/4)
