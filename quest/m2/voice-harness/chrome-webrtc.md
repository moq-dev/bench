# [M] Voice AI Chrome WebRTC P2P Default and Tuned adapters

## Goal

Implement both the stock **Chrome WebRTC P2P Default** and **Chrome WebRTC P2P
Tuned** Voice AI adapters (`adapters/voice-webrtc-chrome/`) driving two
headless Chromium `libwebrtc` peers (Opus audio) through `linux tc netem` over the
orchestrator's dedicated two-netns media-only `veth`, requiring negotiated
`audio/red` + Opus `useinbandfec=1` as the Tuned floor while enabling and
logging Opus DRED and audio NACK whenever Chromium negotiates them in
`adapter.json`.

## Plan

Decided 2026-12-18 (maintainer, `/quest-import` on
[moq-dev/bench#9](https://github.com/moq-dev/bench/issues/9)): ✅ Chrome WebRTC
Tuned SDP contract requires negotiated `audio/red` + Opus `useinbandfec=1` as
the Tuned floor, and enables + logs Opus DRED and audio NACK whenever Chromium
negotiates them in `adapter.json` (rejected: hard-fail if Playwright Chromium
lacks DRED/NACK).

The adapter, its live tests and every scenario kind are implemented in
[`adapters/voice-webrtc-chrome/`](/adapters/voice-webrtc-chrome/README.md).
Remaining: once both grader issues below are settled, run both rows through the
unmodified `python3 -m runner.voice`, covering the Clean gate, each impaired
scenario kind and AEC.

## Hosts

- linux - `runner/voice/` routes UDP verification through the orchestrator's two-netns media-only `veth` harness

## Waiting

- Maintainer: Clean cannot pass for any Chromium WebRTC row because the grader's coverage check rejects unvoiced speech from Opus `voip` mode, which libwebrtc always uses for mono. The pinned `caller-turn-01` scores 88% against a 98% floor with no network at all ([moq-dev/bench#57](https://github.com/moq-dev/bench/issues/57)). How should the grader treat it?
  - Pin the uplink to `caller-turn-03` (Recommended) - both rows pass every unmodified floor on all three seeds, but the `end` placements need retuning and `aec` keeps `caller-turn-01`
  - Change the coverage formula - keeps the asset, but must credit codec noise without crediting loss concealment
- Maintainer: AEC grading rejects every `caller-turn-01` capture because it drops the echo of audio rendered before the caller speaks ([moq-dev/bench#58](https://github.com/moq-dev/bench/issues/58)). Apply the tested fix with a `SCHEMA_VERSION` bump?
  - Apply it (Recommended) - live captures from both rows then grade, and the echo matches what the microphone heard
  - Add word timestamps to the corpus first - also fixes partial overlap, but still scores the first echo as missing

## Related

- [moq-dev/bench#9](https://github.com/moq-dev/bench/issues/9) - parent Voice AI harness and contender matrix issue
- [Chrome WebRTC P2P adapter](/quest/m0/adapters-webrtc/chrome-p2p.md) - shared headless Chromium WebRTC capture and SDP candidate rewriting patterns
