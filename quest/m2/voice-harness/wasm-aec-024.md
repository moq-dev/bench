# [M] Add 0.24 browser Sonora AEC3 AudioWorklet row and bump to voice-epoch-3

## Goal

Add the `0.24` MoQ browser Sonora AEC3 AudioWorklet (`"builtin"`) row alongside
the raw browser AEC baseline on synthetic-RIR double-talk scenarios (showing
honest before/after Wasm Sonora AEC3 ERLE dB, false barge-in rate, and
double-talk WER against `libwebrtc` AEC3), and bump the Voice AI benchmark
epoch to `voice-epoch-3` (`profiles/voice-epoch-3/`).

## Plan

Decided 2026-12-18 (maintainer, `/quest-import` on
[moq-dev/bench#9](https://github.com/moq-dev/bench/issues/9)): ✅ bump to
`voice-epoch-3` for `0.24` Wasm Sonora AEC3 while keeping `voice-epoch-1` and
`voice-epoch-2` profiles and bundles immutable.

Implementation steps:

- Bump the `moq` flake input once `quest/0.24/browser-wasm-aec.md` (gated on
  [kixel-ai/rust2#2021](https://github.com/kixel-ai/rust2/issues/2021)) lands
  on `moq-dev/moq` `main`.
- Create `profiles/voice-epoch-3/` extending `voice-epoch-2` (bumping integer
  `epoch` to `3`, `suite: "voice"`) and add the MoQ JS Sonora AEC3 contender
  row enabling `@moq/publish` `"builtin"` AEC wired to `@moq/watch` `Emitter`'s
  far-end render tap while driving the same live render-tap → RIR + fixed
  acoustic delay → virtual mic loop and preserving the raw browser baseline row
  for transparent before/after comparison.
- Populate runtime `aec_mode` (`"builtin"`, `"browser-baseline"`, or
  `"webrtc-aec3"`) and live `aec::Stats` (ERLE, delay estimate) in
  `adapter.json`.
- Verify a `voice-epoch-3` smoke sweep passes Clean gates, synthetic-RIR
  double-talk scoring, anti-bypass checks, and all-or-nothing packaging.

## Hosts

- linux - full `voice-epoch-3` packager sweep exercises Linux `netem`/netns contenders alongside UDP contenders

## Waiting

- moq-dev/moq: browser Sonora AEC3 AudioWorklet (`quest/0.24/browser-wasm-aec.md`, planned in [moq-dev/moq#12529](https://github.com/moq-dev/moq/pull/12529) and gated on [kixel-ai/rust2#2021](https://github.com/kixel-ai/rust2/issues/2021)) landed on `moq-dev/moq` `main`. Check: [kixel-ai/rust2#2021](https://github.com/kixel-ai/rust2/issues/2021) is closed and pinned `@moq/publish` + `@moq/watch` expose `"builtin"` Sonora AEC3 with a far-end render tap.

## Required

- [Add 0.23 barge-in rows, post-interrupt wire bytes, and bump to voice-epoch-2](/quest/m2/voice-harness/barge-in-023.md) - sequential epoch bump from `voice-epoch-2` to `voice-epoch-3`

## Related

- [moq-dev/bench#9](https://github.com/moq-dev/bench/issues/9) - parent Voice AI harness and contender matrix issue
- [Voice AI barge-in speaker-silence and synthetic-RIR AEC graders](/quest/m2/voice-grader/barge-in-and-aec.md) - synthetic-RIR double-talk AEC grader
