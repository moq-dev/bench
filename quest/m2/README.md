# m2: Voice AI benchmark suite and shootout (bench.moq.dev/voice)

## Goal

Build the 100% offline, deterministic Voice AI black-box corpus and graders,
self-contained Voice AI contender harness (MoQ JS & Native, Chrome WebRTC
Default & Tuned, LiveKit SFU, Go Pion WebRTC, and WebSocket `ws-opus` /
`ws-pcm16` over Linux `netem`/netns), and independent `bench.moq.dev/voice`
shootout view staged across `voice-epoch-1` (`0.22.x`), `voice-epoch-2`
(`0.23` barge-in), and `voice-epoch-3` (`0.24` browser Sonora AEC3).

## Plan

Every quest in `m2` upholds the anti-tamper invariants in `AGENTS.md` (no
bespoke adapter rate control, verified uniform Linux `tc netem` anti-bypass
byte floors, runtime-observed `adapter.json`, Voice AI Clean baseline gates, 3
fixed deterministic seeds with exclusive host lock, epoch-locked profiles and
formulas, and coverage-paired raw metrics with playable audio/video evidence).
`voice-epoch-1` launches `bench.moq.dev/voice` once the `0.22.x` contenders
verify and Chrome 160 is stable, without waiting on `0.23` barge-in or `0.24`
Wasm AEC.
