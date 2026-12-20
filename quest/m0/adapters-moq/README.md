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

Once the upgraded `m0` harness and both child MoQ adapter quests land, run a
smoke sweep across all 4 MoQ rows through `runner/`, confirming two-netns
`tc netem` anti-bypass checks (`impairment.report.json`), layer attribution
(impairment vs transport vs encoder vs playout), startup metrics, and valid
side-by-side MP4s. Any real MoQ performance/adaptation/sync gap uncovered is
filed as an issue on `moq-dev/moq` (never hidden by tweaking profiles or
adapters).

## Required

- [Verify upgraded m0 harness (netem, warmup, simulcast) end-to-end](/quest/m0/netem-warmup/README.md) - upgraded Linux two-netns `tc netem`, uniform warmup/steady-state grading, and ladder verification harness

## Closes

- [moq-dev/bench#4](https://github.com/moq-dev/bench/issues/4)
