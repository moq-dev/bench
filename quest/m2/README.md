# m2: Voice AI benchmark suite and shootout (bench.moq.dev/voice)

## Goal

Build the 100% offline, deterministic Voice AI black-box corpus and graders,
self-contained Voice AI contender harness (MoQ JS & Native, Chrome WebRTC
Default & Tuned, LiveKit SFU, Go Pion WebRTC, and WebSocket `ws-opus` /
`ws-pcm16` over Linux `netem`/netns), and independent `bench.moq.dev/voice`
shootout view for `voice-epoch-3` (`0.22.x`). Future `0.23` barge-in and
`0.24` browser AEC epochs will be planned once upstream `moq` lands them.

## Plan

Every quest in `m2` upholds the anti-tamper invariants in `AGENTS.md` (no
bespoke adapter rate control, verified uniform Linux `tc netem` anti-bypass
byte floors, runtime-observed `adapter.json`, Voice AI Clean baseline gates, 3
fixed deterministic seeds with exclusive host lock, epoch-locked profiles and
formulas, and coverage-paired raw metrics with playable audio/video evidence).
`voice-epoch-1` launched `bench.moq.dev/voice` on pinned Chromium 161 with the
`0.22.x` contenders, without waiting on Chrome 160 stable, `0.23` barge-in, or
`0.24` Wasm AEC. `voice-epoch-2` introduced three max latencies per caller test
(cancelled before publication), and `voice-epoch-3` replaced `voice-epoch-1` in
production, adding when the last speech arrived before the agent plays what is
queued.
