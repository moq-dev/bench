# [XS] Verify all 5 v1 WebRTC adapters end-to-end

## Goal

Confirm all 5 v1 WebRTC adapters (Chrome P2P, Pion P2P, `str0m` P2P, LiveKit
SFU, mediasoup SFU) pass the Clean baseline gate, verified `adapter.json`
(H.264 + Opus, `webrtc-udp`, ICE routed through `moq-shaper`), and a full
end-to-end smoke sweep through `runner/` across both Bufferbloat and
LiveTok-parity profiles.

## Plan

Once every child WebRTC adapter quest lands, run a full smoke sweep across all
5 WebRTC rows through `runner/` (at least 1 representative profile per suite
plus `clean`), verifying zero shaper bypasses, zero codec mismatches, and valid
graded reports + side-by-side MP4s. Fix any wiring discrepancies in the
orchestrator registry.

## Closes

- [moq-dev/bench#5](https://github.com/moq-dev/bench/issues/5)
