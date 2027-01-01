# [S] Enable MoQ browser Wasm AEC in staged Voice Epoch 6

## Goal

Switch `adapters/voice-moq-js/` from the uncancelled `aec_mode: "off"` baseline
to stock `@moq/publish` / `@moq/watch` browser Wasm AEC once upstream
[moq-dev/moq#14139](https://github.com/moq-dev/moq/issues/14139) lands, record
its runtime-observed canceller mode (`aec_mode: "moq-wasm-aec"`) and
`capture_settings` in `adapter.json`, and evaluate MoQ browser AEC head-to-head
against Chrome AEC3 and LiveKit on the unified `aec` echo room in staged Voice
Epoch 6 (`VISION.md` North-Star Bet #6).

## Plan

Decided 2027-01-01 (maintainer, `/quest-plan` vision backlog audit):

- ✅ Track MoQ browser Wasm AEC explicitly in `quest/` with an upstream
  `## Waiting` entry on `moq-dev/moq#14139` (rather than leaving it buried in
  `quest/m2/README.md` prose) so `quest waiting` surfaces it automatically the
  moment upstream lands native-Rattle Wasm AEC3 + playback reference bridging.
- ✅ Keep the uncancelled `aec_mode: "off"` diagnostic reference available in
  calibration tests (`grader/voice-calibrate`) while measuring MoQ JS's shipped
  Wasm AEC on the live `aec` matrix row (`AGENTS.md` Rules 1, 3, 8: zero custom
  DSP in the adapter).

Implementation steps:

- Bump the `moq` flake input in `flake.lock` to a revision closing
  [moq-dev/moq#14139](https://github.com/moq-dev/moq/issues/14139) (stock
  `@moq/publish` + `@moq/watch` browser Wasm AEC).
- In `adapters/voice-moq-js/page.js`, enable `@moq/publish`'s shipped browser
  AEC option on `--call-mode aec` (feeding `@moq/watch`'s public played-audio
  reference per the upstream API, with Chromium's own `echoCancellation: false`
  still verified via `capture_settings` so Chrome AEC3 cannot mask MoQ's Wasm
  AEC).
- Populate runtime-observed `aec_mode: "moq-wasm-aec"` from the live
  `@moq/publish` state (`AGENTS.md` Rule 3), update `runner/voice/contract.py`,
  `publish/voice.json`, and `site/src/components/voice/Echo.astro` badge labels
  for staged Epoch 6 while preserving Epochs 3–5 historical `"off"` labels.
- Run the 3-seed live Linux `aec` sweep comparing `moq-js-direct` /
  `moq-js-relay` (Wasm AEC), `webrtc-chrome-default`, `webrtc-chrome-tuned`,
  and `webrtc-livekit-sfu` on ERLE, AECMOS, double-talk WER, and speech
  coverage—publishing honest results regardless of whether Wasm AEC beats or
  trails Chrome AEC3 (`VISION.md` Bet #6).
- Run `just check` and `just ci`.

## Waiting

- moq-dev/moq: wait until [moq-dev/moq#14139](https://github.com/moq-dev/moq/issues/14139) (retargeted browser Wasm AEC3 + playback reference bridge in `@moq/publish` and `@moq/watch`) is closed on `moq-dev/moq` `main`. Check: [moq-dev/moq#14139](https://github.com/moq-dev/moq/issues/14139) is closed on upstream `main` and `@moq/publish` exposes stock browser Wasm AEC (bumping `flake.lock` is this quest's first implementation step).

## Required

- [Verify and cut over to Voice Epoch 5](/quest/m6/verify-voice-epoch-5.md) - Voice Epoch 5 cuts over before Epoch 6 is staged

## Hosts

- linux - live Chromium PulseAudio `room.py` AEC tests run on Linux

## Related

- [Retire Symbol.for("@moq/watch/rendered") onto @moq/watch public PCM tap](/quest/m8/retire-moq-watch-rendered-symbol.md) - upstream playback tap foundation
- [Expand Voice corpus to deterministic multi-speaker and multi-accent set](/quest/m11/voice-multi-speaker-corpus.md) - sibling staged Voice Epoch 6 upgrade
- [Add track-swap barge-in (STFU) scenarios in staged Voice Epoch 6](/quest/m11/voice-epoch-6-barge-in-stfu.md) - sibling staged Voice Epoch 6 upgrade
