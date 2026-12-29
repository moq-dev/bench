# [M] Voice Epoch 4: unify browser AEC room and recalibrate echo scenario

## Goal

Eliminate the duplicate Web Audio echo room in `adapters/voice-moq-js/page.js`
so every browser Voice row runs through the single shared PulseAudio virtual
sound card (`adapters/chromium/room.py`), record full `track.getSettings()`
across browser rows, diagnose LiveKit's 107% WER echo failure (`#250`), and
recalibrate `aec` in staged Voice Epoch 4 so the test cleanly separates working
canceller implementations from the uncancelled baseline.

## Plan

Decided 2026-12-28 (maintainer, `/quest-plan`):

- ✅ Include the shared AEC room consolidation and `#250` diagnosis/calibration
  in the batched staged **Voice Epoch 4** reset so `aec` is apples-to-apples
  across Chrome, LiveKit, MoQ JS, and future Wasm AEC (`VISION.md`) (rejected:
  keep two separate room simulators; bump an extra epoch just for `#250`).

Implementation steps:

- **Unify all browser Voice rows onto `adapters/chromium/room.py`**:
  - Route `adapters/voice-moq-js` in `aec` mode through `openRoom()`
    (`adapters/chromium/room.py` PulseAudio pipe-sink / pipe-source sound card)
    using Chromium's `getUserMedia()` microphone capture and real speaker
    output, matching `voice-webrtc-chrome` and `voice-webrtc-livekit`.
  - Delete the duplicate Web Audio `ConvolverNode` + `DelayNode` + `GainNode`
    room simulator in `adapters/voice-moq-js/page.js`.
  - Verify `runner/voice/presentation.py` accepts `{"device": "room"}`
    uniformly for all browser AEC rows.
- **Diagnose LiveKit's `aec` failure and log full capture settings (`#250`)**:
  - Record full `MediaStreamTrack.getSettings()` (including `echoCancellation`,
    `noiseSuppression`, `autoGainControl`, `voiceIsolation`, `sampleRate`,
    `channelCount`) in `adapter.json` for both `voice-webrtc-chrome` and
    `voice-webrtc-livekit` (and `voice-moq-js`), verifying no hidden setting
    diverges silently.
  - Measure actual far-end convergence lead (`far_lead_ms` vs. when the
    LiveKit SFU delivers the reply to the room speaker and when the caller
    starts speaking) and identify why LiveKit scored 107% WER / 0% entities
    while Chrome scored 60–67% WER using the same Chromium AEC3.
  - Fix any harness bug (e.g. room timing / convergence lead or capture
    routing) without weakening gates or adding bespoke DSP (`AGENTS.md` Rules
    1, 4, 8); if a real LiveKit SDK bug is uncovered, document it honestly and
    file upstream.
- **Recalibrate `aec` parameters in staged `profiles/voice-epoch-4/policy.toml`**:
  - Sweep `enr_db` and `far_lead_ms` locally against Chrome default, Chrome
    tuned, LiveKit SFU, and uncancelled MoQ JS so the scenario stays challenging
    (uncancelled MoQ JS fails hard) while working AEC3 implementations operate
    well above the 60% WER floor and can actually be ranked (`#250`).
- **Validation**:
  - Add unit tests in `adapters/chromium/test_room.py` and
    `adapters/voice-moq-js/` covering unified room capture and mandatory
    `capture_settings` reporting, plus live Linux `aec` tests for Chrome,
    LiveKit, and MoQ JS.
  - Run `just check` and `just ci`.

## Required

- [Replace scattered Voice metric and epoch definitions with a single declarative registry](/quest/m3/voice-metric-registry.md) - provides the staged Voice Epoch 4 registry and `--epoch` selector

## Hosts

- linux - PulseAudio virtual room, Chromium AEC3, and live Linux netem Voice tests run on Linux

## Closes

- [moq-dev/bench#250](https://github.com/moq-dev/bench/issues/250)

## Related

- [Verify and cut over to Voice Epoch 4](/quest/m3/verify-voice-epoch-4.md) - rehearses and cuts over all staged Voice Epoch 4 changes together
