# [M] Add 0.23 barge-in rows, post-interrupt wire bytes, and bump to voice-epoch-2

## Goal

Add the `0.23` declarative `moq-hang-05` rendition `start`/`end` barge-in rows
using `rs/moq-agent` and `@moq/agent` alongside equivalent interruption flows
across all WebRTC and WebSocket contenders, wire orchestrator-boundary
post-interrupt wire-byte snapshots into the barge-in grader, and bump the Voice
AI benchmark epoch to `voice-epoch-2` (`profiles/voice-epoch-2/`).

## Plan

Decided 2026-12-18 (maintainer, `/quest-import` on
[moq-dev/bench#9](https://github.com/moq-dev/bench/issues/9)):

- ✅ Epoch phasing: bump to `voice-epoch-2` for `0.23` barge-in without
  retroactively altering `voice-epoch-1` profiles or published bundles.
- ✅ Post-interrupt wire-byte measurement: sample socket/interface byte
  counters at barge-in onset and speaker-silence in the orchestrator, working
  uniformly across `moq-shaper` and Linux `netem`/netns with zero new upstream
  `moq-dev/moq` trace blocker (rejected: upstream `moq-shaper` trace extension;
  drop wire bytes).

Implementation steps:

- Bump the `moq` flake input once `quest/0.23/hang-rendition-window.md` and
  `quest/0.23/agent/` land on `moq-dev/moq` `main`.
- Create `profiles/voice-epoch-2/` carrying forward `voice-epoch-1` profiles
  plus timed mid-reply barge-in scenarios (caller speech onset mid-TTS burst
  under clean and impaired/high-RTT links) and bump `epoch` to
  `"voice-epoch-2"`.
- Add `rs/moq-agent` and `@moq/agent` barge-in rows using declarative
  `moq-hang-05` rendition `start`/`end` truncation, alongside each WebRTC
  (Chrome Default & Tuned, LiveKit SFU, Go Pion) and WebSocket (`ws-opus`,
  `ws-pcm16`) stack's own natural interruption path (exposing TCP send-buffer
  drain vs QUIC/MoQ immediate truncation honestly).
- Wire orchestrator byte-counter snapshots (`moq-shaper` stats and Linux
  `ip -s link`) at `barge_in_onset_ms` and `barge_in_stop_ms` into
  `grader/voice/`'s barge-in scorer to publish `barge_in_stop_ms`,
  `barge_in_post_stop_leak_ms`, and `post_interrupt_wire_bytes`.
- Verify a full `voice-epoch-2` smoke sweep passes Clean gates, anti-bypass
  checks, and all-or-nothing bundle packaging.

## Hosts

- linux - full `voice-epoch-2` smoke sweep exercises Linux `netem`/netns WebSocket TCP contenders alongside UDP contenders

## Waiting

- moq-dev/moq: declarative `moq-hang-05` rendition `start`/`end` windows (`quest/0.23/hang-rendition-window.md`) and conversational agent packages `rs/moq-agent` / `@moq/agent` (`quest/0.23/agent/`) landed on `moq-dev/moq` `main`. Check: `moq-dev/moq` `main` removes `quest/0.23/hang-rendition-window.md` and `quest/0.23/agent/` and exports `moq-agent` / `@moq/agent` with rendition `end` truncation.

## Required

- [Verify all 0.22.x voice-epoch-1 contenders end-to-end](/quest/m2/voice-harness/epoch-1-verify.md) - builds `voice-epoch-2` on top of verified `voice-epoch-1` contenders and grader

## Related

- [moq-dev/bench#9](https://github.com/moq-dev/bench/issues/9) - parent Voice AI harness and contender matrix issue
- [Voice AI barge-in speaker-silence and synthetic-RIR AEC graders](/quest/m2/voice-grader/barge-in-and-aec.md) - speaker-silence stop latency grader
