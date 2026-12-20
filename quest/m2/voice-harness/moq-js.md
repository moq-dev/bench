# [M] Voice AI MoQ JS Direct and Relay adapters

## Goal

Implement the `voice-epoch-1` MoQ JS Direct (asymmetric browser↔server) and
MoQ JS Relay (`@moq/publish` → `moq-relay` → `@moq/watch`) Voice AI adapters
(`adapters/voice-moq-js/`) transporting Opus over WebTransport with
faster-than-real-time TTS utterance publishing, `@moq/watch` bounded
`lookahead` playout, `max_latency` Pareto sweeps, mid-utterance `linux tc netem`
UDP IP-rebind roaming, cold connect timing, and baseline browser synthetic-RIR
AEC measurement, emitting runtime-observed `adapter.json`.

## Plan

- Consume `@moq/publish` and `@moq/watch` from the pinned `moq` flake/checkout
  and `moq-relay` from `flake.nix` (`moq.packages.${system}.moq-relay`).
- Implement both Direct (browser caller ↔ local MoQ server endpoint, tagged
  `topology: "direct-browser-server"`) and Relay (`@moq/publish` → `moq-relay`
  → `@moq/watch`) over WebTransport with WebSocket fallback disabled/voided so
  all impaired packets traverse `linux tc netem` at the orchestrator's
  `--impairment-endpoint` over the dedicated two-netns media-only `veth`.
- Drive uplink caller Opus utterances with the profile's `max_latency` setting
  for the bounded Pareto sweep, and publish downlink TTS replies faster than
  real time into `@moq/watch` with bounded `lookahead` playout so buffered
  audio plays smoothly across 500 ms–2 s mid-reply blackouts.
- Wire the baseline browser synthetic-RIR double-talk AEC scenario using the
  live render-tap → RIR + fixed acoustic delay → virtual mic loop (capturing
  actual rendered far-end audio for `grader/voice/rir.py` ERLE scoring and
  recording `aec_mode: "browser-baseline"` in `adapter.json`) so
  `voice-epoch-1` transparently measures MoQ's pre-Wasm-AEC baseline before
  `voice-epoch-3` adds Sonora AEC3.
- Populate `adapter.json` from live WebTransport session, catalog, `moq` git
  SHA, negotiated Opus track, `lookahead_ms` / `max_latency_ms`, `aec_mode`,
  and layer diagnostics.
- Verify Voice AI Clean baseline gate + burst/Pareto, TTS-burst, IP-rebind,
  cold connect, and baseline RIR-AEC runs pass `linux tc netem` anti-bypass checks.

## Hosts

- linux - `runner/voice/` routes UDP verification through the orchestrator's two-netns media-only `veth` harness

## Required

- [Voice AI anti-tamper orchestrator, impairment profiles, and Linux netem harness](/quest/m2/voice-harness/orchestrator.md) - Voice AI adapter CLI contract, `profiles/voice-epoch-1/`, and anti-bypass runner

## Related

- [moq-dev/bench#9](https://github.com/moq-dev/bench/issues/9) - parent Voice AI harness and contender matrix issue
- [MoQ JS Relay adapter (@moq/publish -> moq-relay -> @moq/watch)](/quest/m0/adapters-moq/js-relay.md) - shared Chromium `@moq/publish` and `@moq/watch` capture harness patterns
