# [M] Voice AI MoQ Native Direct and Relay adapters

## Goal

Implement the `voice-epoch-1` MoQ Native Direct (`moq` ↔ `moq`) and MoQ Native
Relay (`moq` → `moq-relay` → `moq`) Voice AI adapters
(`adapters/voice-moq-native/`) using shipped `rs/moq-watch` bounded `lookahead`
buffered playout and Opus audio over QUIC, exercising uplink `max_latency`
Pareto sweeps, faster-than-real-time downlink TTS bursts, mid-utterance UDP
IP-rebind migration, and cold connect sweeps with runtime-observed
`adapter.json`.

## Plan

- Bump the `moq` flake input once `quest/0.22.x/voice-ai-bench/native-lookahead.md`
  lands on `moq-dev/moq` `main` and drive the shipped `moq` / `moq-relay`
  binaries (or a thin benchmark WAV driver around `rs/moq-watch`'s
  `Config::lookahead` with zero bespoke rate control or custom media hacks).
- Implement both Direct (zero relay hop over QUIC) and Relay (`moq` →
  `moq-relay` → `moq`) routed through `linux tc netem` at the orchestrator's
  `--impairment-endpoint` over the dedicated two-netns media-only `veth`.
- Configure bounded `lookahead` playout for downlink faster-than-real-time TTS
  bursts and pass the scenario's `max_latency` budget for uplink burst/Pareto
  runs.
- Exercise mid-utterance `linux tc netem` UDP `rebind = true` (real QUIC connection
  migration) and `20 ms` / `80 ms` / `200 ms` RTT cold-connect sweeps.
- Emit `adapter.json` from live `moq` session/metrics state (QUIC transport,
  negotiated Opus, `moq` git SHA, `lookahead_ms`, `max_latency_ms`, bytes
  sent/received).
- Verify Voice AI Clean baseline gate + impaired profiles pass `linux tc netem`
  anti-bypass verification.

## Hosts

- linux - `runner/voice/` routes UDP verification through the orchestrator's two-netns media-only `veth` harness

## Waiting

- moq-dev/moq: native Rust bounded `lookahead` playout in `rs/moq-mux::sync`, `rs/moq-audio::playout`, and `rs/moq-watch` (planned in `quest/0.22.x/voice-ai-bench/native-lookahead.md` via [moq-dev/moq#12529](https://github.com/moq-dev/moq/pull/12529)). Check: pinned `moq` revision exposes `lookahead` on `moq_watch::Config` (and/or `moq play --lookahead`) and plays an 8 s audio burst delivered in 1.5 s without skipping.

## Required

- [Voice AI anti-tamper orchestrator, impairment profiles, and Linux netem harness](/quest/m2/voice-harness/orchestrator.md) - Voice AI adapter CLI contract, `profiles/voice-epoch-1/`, and anti-bypass runner

## Related

- [moq-dev/bench#9](https://github.com/moq-dev/bench/issues/9) - parent Voice AI harness and contender matrix issue
- [MoQ Native (Direct + Relay) and MoQ JS Direct adapters](/quest/m0/adapters-moq/native-and-js-direct.md) - shared headless `moq` CLI audio I/O conventions
