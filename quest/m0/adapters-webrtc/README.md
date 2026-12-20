# [XS] Verify all 5 v1 WebRTC adapters end-to-end

## Goal

Confirm all 5 v1 WebRTC adapters (Chrome P2P, Pion P2P, `str0m` P2P, LiveKit
SFU, mediasoup SFU) pass the uniform steady-state Clean baseline gate,
first-class startup metrics, verified `adapter.json` (H.264 + Opus,
`webrtc-udp`, isolated two-netns `veth` ICE path, runtime simulcast RID
verification for SFUs), and a full end-to-end smoke sweep through `runner/`
across both Bufferbloat and LiveTok-parity profiles.

## Plan

Once the upgraded `m0` harness and every child WebRTC adapter quest land, run a
full smoke sweep across all 5 WebRTC rows through `runner/` (at least 1
representative profile per suite plus `clean`), verifying zero netns/netem
bypasses (`impairment.report.json`), zero codec or simulcast mismatches,
startup metrics, and valid graded reports + side-by-side MP4s. Fix any wiring
discrepancies in the orchestrator registry.

## Required

- [Verify upgraded m0 harness (netem, warmup, simulcast) end-to-end](/quest/m0/netem-warmup/README.md) - upgraded Linux two-netns `tc netem`, uniform warmup/steady-state grading, and simulcast RID verification harness

## Closes

- [moq-dev/bench#5](https://github.com/moq-dev/bench/issues/5)
