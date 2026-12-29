# [M] Voice Epoch 4: unify browser AEC room and recalibrate echo scenario

## Goal

Unify all browser Voice rows onto the single shared PulseAudio virtual sound
card (`adapters/chromium/room.py`) for staged Voice Epoch 4, record full
`track.getSettings()` across browser rows, diagnose LiveKit's 107% WER echo
failure (`#250`), and recalibrate `aec` in `profiles/voice-epoch-4/` so the
test cleanly separates working canceller implementations from the uncancelled
MoQ JS baseline without altering active Voice Epoch 3 before cutover.

## Plan

Decided 2026-12-28 (maintainer, `/quest-plan`):

- ✅ Include the shared AEC room consolidation and `#250` diagnosis/calibration
  in the batched staged **Voice Epoch 4** reset so `aec` is apples-to-apples
  across Chrome, LiveKit, MoQ JS, and future Wasm AEC (`VISION.md`) (rejected:
  keep two separate room simulators; bump an extra epoch just for `#250`).

Implementation steps:

- **Stage `profiles/voice-epoch-4/policy.toml` and `--epoch` adapter forwarding
  if not yet created by a sibling Epoch 4 quest**:
  - If `profiles/voice-epoch-4/policy.toml` and `staged = 4` (`[epochs.4]`,
    `schema_version = 21`) in `profiles/voice/epochs.toml` are not yet on
    `main`, copy `profiles/voice-epoch-3/policy.toml` with `epoch = 4` and
    register `staged = 4` (leaving `active = 3` and `profiles/voice-epoch-3/`
    untouched), so all five Voice Epoch 4 quests can land concurrently in any
    order.
  - Ensure `runner/voice/network.py` forwards `--epoch` (or an explicit Epoch 4
    behavior flag) to Voice adapters and gate the PulseAudio room path in
    `adapters/voice-moq-js` on `--epoch 4` (keeping active Voice Epoch 3's
    existing Web Audio room untouched for the monthly cron until
    [Verify and cut over to Voice Epoch 4](/quest/m3/verify-voice-epoch-4.md)
    flips `active = 4` and deletes the old Web Audio `ConvolverNode` room from
    `adapters/voice-moq-js/page.js`).
- **Unify all browser Voice rows onto `adapters/chromium/room.py` in Epoch 4**:
  - Route `adapters/voice-moq-js` in `aec` mode through `openRoom()`
    (`adapters/chromium/room.py` PulseAudio pipe-sink / pipe-source sound card)
    using `navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: false, noiseSuppression: false, autoGainControl: false } })`
    so MoQ JS remains a true uncancelled browser baseline (never enabling
    Chromium's AEC3 behind the `browser-baseline` label) until upstream Wasm
    AEC lands.
  - Derive `aec_mode` directly from `track.getSettings()` on MoQ JS, Chrome,
    and LiveKit, and verify `runner/voice/presentation.py` accepts
    `{"device": "room"}` uniformly for all browser AEC rows.
- **Diagnose LiveKit's `aec` failure and log full capture settings (`#250`)**:
  - Record full `MediaStreamTrack.getSettings()` (including `echoCancellation`,
    `noiseSuppression`, `autoGainControl`, `voiceIsolation`, `sampleRate`,
    `channelCount`) in `adapter.json` for `voice-webrtc-chrome`,
    `voice-webrtc-livekit`, and `voice-moq-js`, verifying no hidden constraint
    diverges silently.
  - Measure actual far-end convergence lead (`far_lead_ms` vs. when the LiveKit
    SFU delivers the reply to the room speaker and when the caller starts
    speaking) and identify why LiveKit scored 107% WER / 0% entities while
    Chrome scored 60–67% WER using the same Chromium AEC3.
  - Fix any harness bug (e.g. room timing / convergence lead or capture
    routing) without weakening gates or adding bespoke DSP (`AGENTS.md` Rules
    1, 4, 8); if a real LiveKit SDK bug is uncovered, document it honestly and
    file upstream.
- **Recalibrate `aec` parameters in staged `profiles/voice-epoch-4/policy.toml`**:
  - Sweep `enr_db` and `far_lead_ms` locally against Chrome default, Chrome
    tuned, LiveKit SFU, and uncancelled MoQ JS (`echoCancellation: false`) so
    the scenario stays challenging (uncancelled MoQ JS fails hard) while
    working AEC3 implementations operate well above the 60% WER floor and can
    actually be ranked (`#250`).
- **Validation**:
  - Add unit tests in `adapters/chromium/test_room.py` and
    `adapters/voice-moq-js/` covering unified room capture, `echoCancellation:
    false` verification on MoQ JS, mandatory `capture_settings` reporting, and
    unchanged Voice Epoch 3 behavior, plus live Linux `aec` tests for Chrome,
    LiveKit, and MoQ JS on `--epoch 4`.
  - Run `just check` and `just ci`.

## Required

- [Replace scattered Voice metric and epoch definitions with a single declarative registry](/quest/m3/voice-metric-registry.md) - provides the staged Voice Epoch 4 registry and `--epoch` selector

## Hosts

- linux - PulseAudio virtual room, Chromium AEC3, and live Linux netem Voice tests run on Linux

## Closes

- [moq-dev/bench#250](https://github.com/moq-dev/bench/issues/250)

## Related

- [Verify and cut over to Voice Epoch 4](/quest/m3/verify-voice-epoch-4.md) - rehearses and cuts over all staged Voice Epoch 4 changes together and deletes the old Epoch 3 Web Audio room branch
