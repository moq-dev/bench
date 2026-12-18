# [XS] Verify all 0.22.x voice-epoch-1 contenders end-to-end

## Goal

Verify all `0.22.x` `voice-epoch-1` Voice AI contenders (MoQ JS Direct & Relay,
MoQ Native Direct & Relay, Chrome WebRTC Default & Tuned, LiveKit SFU, Go Pion
WebRTC, and WebSocket `ws-opus` & `ws-pcm16`) end-to-end through `runner/voice/`
and `grader/voice/`, confirming Voice AI Clean baseline gates, unified
`impairment.report.json` anti-bypass proofs, runtime-observed `adapter.json`,
and playable conversation clips, unlocking `bench.moq.dev/voice` launch without
waiting on `0.23` barge-in or `0.24` Wasm AEC.

## Plan

Once all `0.22.x` contender adapters and `quest/m2/voice-grader/` land, run an
end-to-end verification sweep across every `voice-epoch-1` row and scenario
(Clean, uplink bursts + bounded `max_latency` Pareto points, downlink TTS
burst, mid-utterance IP-rebind, cold connect, and baseline browser RIR-AEC):

- Confirm the all-or-nothing packager emits a valid `runs/voice-epoch-1/<run-id>/`
  bundle with paired raw metrics, unified `impairment.report.json`,
  `adapter.json`, `voice-timeline.jsonl`, `transcript.json`, and playable
  `conversation.wav` / `comparison.mp4` evidence.
- File upstream issues on `moq-dev/moq` for any genuine MoQ adaptation,
  connection-migration, or `lookahead` gaps uncovered (never hiding gaps by
  tweaking profiles or adapters).

## Hosts

- linux - end-to-end verification includes Linux `netem`/netns WebSocket TCP contenders

## Required

- [Verify all Voice AI graders end-to-end against pinned corpus](/quest/m2/voice-grader/README.md) - verified `voice-epoch-1` black-box graders and pinned corpus
- [Voice AI MoQ JS Direct and Relay adapters](/quest/m2/voice-harness/moq-js.md) - MoQ JS Direct and Relay rows
- [Voice AI MoQ Native Direct and Relay adapters](/quest/m2/voice-harness/moq-native.md) - MoQ Native Direct and Relay rows
- [Voice AI Chrome WebRTC P2P Default and Tuned adapters](/quest/m2/voice-harness/chrome-webrtc.md) - Chrome WebRTC Default and Tuned rows
- [Voice AI LiveKit SFU and Go Pion WebRTC adapters](/quest/m2/voice-harness/livekit-and-pion.md) - LiveKit SFU and Go Pion WebRTC rows
- [Voice AI WebSocket TCP (ws-opus and ws-pcm16) adapters over Linux netem](/quest/m2/voice-harness/websocket-tcp.md) - WebSocket TCP `ws-opus` and `ws-pcm16` rows

## Related

- [moq-dev/bench#9](https://github.com/moq-dev/bench/issues/9) - parent Voice AI harness and contender matrix issue
- [Publish Voice AI shootout view (bench.moq.dev/voice), R2 bundles, and monthly schedule](/quest/m2/voice-site-and-schedule.md) - unblocked once `voice-epoch-1` verification passes
