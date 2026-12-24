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

Once all `0.22.x` contender adapters land, run an end-to-end verification
sweep across every `voice-epoch-1` row and scenario
(Clean, uplink bursts + bounded `max_latency` Pareto points, downlink TTS
burst, mid-utterance IP-rebind, cold connect, and baseline browser RIR-AEC):

- Confirm the all-or-nothing packager emits a valid `runs/voice-epoch-1/<run-id>/`
  bundle with paired raw metrics, unified `impairment.report.json`,
  `adapter.json`, `voice-timeline.jsonl`, `transcript.json`, and playable
  `conversation.wav` / `comparison.mp4` evidence.
- Check that every Opus row is compared fairly: `webrtc-pion-p2p` and the
  Chrome and LiveKit WebRTC rows encode in libopus `voip` mode, while the native
  MoQ rows and `ws-opus` use `audio` mode at the same 32 kbps. Check which mode
  the MoQ JS rows use in each direction (WebCodecs up, libav.js down). Measure
  what the mode alone is worth, then settle with `quest advise` whether to align
  or disclose it.
- File upstream issues on `moq-dev/moq` for any genuine MoQ adaptation,
  connection-migration, or `lookahead` gaps uncovered (never hiding gaps by
  tweaking profiles or adapters).

## Hosts

- linux - end-to-end verification includes Linux `netem`/netns WebSocket TCP contenders

## Waiting

- moq-dev/bench: the harness fixes that would make this run stale must land first: one speaker plane for every Voice row ([moq-dev/bench#81](https://github.com/moq-dev/bench/pull/81)), voiding CPU-starved captures ([moq-dev/bench#85](https://github.com/moq-dev/bench/pull/85)), and stock Chromium 161 for every browser row, finished on the local branch `chore/chromium-161` and waiting for [moq-dev/bench#83](https://github.com/moq-dev/bench/pull/83). Check: all three PRs are merged, and the dev shell's Chromium reports version 161.

## Related

- [moq-dev/bench#9](https://github.com/moq-dev/bench/issues/9) - parent Voice AI harness and contender matrix issue
- [Publish the first Voice run on bench.moq.dev/voice](/quest/m2/voice-site-and-schedule.md) - unblocked once `voice-epoch-1` verification passes
