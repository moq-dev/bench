# [M] Unify browser Voice WebRTC driver, audio track worker, and LiveKit launcher

## Goal

Finish the browser-adapter unification started for A/V rows by consolidating
`livekit-server` startup and JWT minting across A/V and Voice into one
`adapters/chromium/livekit.mjs` module, moving `adapters/voice-webrtc-livekit`
audio pacing and capture off the main thread onto a shared
`adapters/chromium/voice-track.mjs` worker, and extracting a shared
`driveVoice()` session host in `adapters/chromium/driver.mjs` for the Chrome
and LiveKit Voice WebRTC adapters — without altering any published epoch-1
manifest, capture plane, or anti-bypass check.

## Plan

Verified structural duplication on `main`:

- **Two-language LiveKit SFU launcher & mono-Opus SDP patch**:
  `adapters/webrtc-livekit-sfu/run` (Python) and
  `adapters/voice-webrtc-livekit/session.mjs` (Node.js) both generate a 32-byte
  key, mint HS256 JWT tokens, serialize a `livekit-server` config, spawn
  `livekit-server`, scan logs for `"starting LiveKit server"`, parse its
  runtime version, and tear down the server. Both LiveKit browser pages
  (`adapters/webrtc-livekit-sfu/room.js` and
  `adapters/voice-webrtc-livekit/page.mjs`) also duplicate the same
  `RTCPeerConnection` subclass that strips `;stereo=1` on
  `setLocalDescription` so received audio stays mono for the shared 48 kHz
  track processor.
- **Duplicated Voice audio track pacing & main-thread contention in LiveKit**:
  `adapters/voice-webrtc-chrome/track.mjs` runs 10 ms
  `MediaStreamTrackGenerator` live-mic/TTS pacing (silence until speech starts,
  20 ms chunk hand-off timestamps) and `MediaStreamTrackProcessor` 48 kHz mono
  capture inside a dedicated Worker. `adapters/voice-webrtc-livekit/page.mjs`
  (`microphone()`, `listen()`, `record()`) duplicates the same generator,
  processor, `AudioContext.outputLatency` validation, and `'capture'` HTTP PCM
  upload on the main page event loop alongside signaling and `getStats()`.
- **No shared Voice equivalent of A/V `drive()` for browser WebRTC rows**:
  `adapters/chromium/driver.mjs` provides `drive()` for A/V browser rows,
  whereas `adapters/voice-webrtc-chrome/session.mjs` and
  `adapters/voice-webrtc-livekit/session.mjs` each re-implement config loading,
  optional `openRoom()` AEC lifecycle, `open()` + `calibrate()`, monotonic
  JSONL `events_out` emission, `interfaceOf(ip)` resolution, `'capture'` HTTP
  PCM WAV writing, `{downlink_,}timestamps.json` output, and `session.race()`
  teardown. (`adapters/voice-moq-js/caller.mjs` is already a thin wrapper over
  `open()` with no PulseAudio room or WAV output and stays untouched.)

Implementation steps:

1. **Extract shared `adapters/chromium/livekit.mjs`**:
   - Provide `mintToken(key, identity, grants)` and `startLiveKit(options)`
     (config creation, `livekit-server` spawn, JSON log capture, `"starting
     LiveKit server"` ready/version extraction, and deterministic kill/wait).
   - Migrate `adapters/voice-webrtc-livekit/session.mjs` onto `livekit.mjs`.
   - Migrate `adapters/webrtc-livekit-sfu/driver.mjs` onto `livekit.mjs`
     (mirroring how `adapters/webrtc-mediasoup-sfu/driver.mjs` spawns `sfu.mjs`
     in the `peer` role), reducing `adapters/webrtc-livekit-sfu/run` to a thin
     `webrtc()` entrypoint matching `webrtc-chrome-p2p/run` and
     `webrtc-mediasoup-sfu/run` while preserving `server_pid`,
     `versions.livekit`, veth/loopback candidate checks, and peer-outlives-impaired
     ordering.
   - Share the mono-Opus `RTCPeerConnection` SDP helper between
     `adapters/webrtc-livekit-sfu/room.js` and
     `adapters/voice-webrtc-livekit/page.mjs` via
     `adapters/chromium/webrtc-stats.mjs` (keeping it minimal and noting the
     upstream SDK stereo renegotiation behavior).

2. **Promote `adapters/chromium/voice-track.mjs` and shared Voice audio helpers**:
   - Move `adapters/voice-webrtc-chrome/track.mjs` (and its unit test
     `track.test.mjs`) to `adapters/chromium/voice-track.mjs`, served
     automatically by `adapters/chromium/driver.mjs:open()`.
   - Add shared `voiceSource()`, `voiceCapture()`, and `uploadVoiceCapture()`
     (validating `AudioContext.outputLatency` when playing to a speaker,
     computing `recording(blocks, origin)` from `audio.mjs`, shifting capture
     timestamps, and uploading PCM via HTTP `'capture'`) in
     `adapters/chromium/media.mjs`.
   - Migrate both `adapters/voice-webrtc-chrome/peer.js` and
     `adapters/voice-webrtc-livekit/page.mjs` onto the shared worker and upload
     helpers so LiveKit Voice paces and captures audio off the main event loop
     identically to Chrome WebRTC Voice. This improves adapter harness parity
     without changing any locked profile or grader formula (`AGENTS.md` Rule 6:
     epoch 1 locks profiles and formulas rather than adapter behavior, and
     `Trends` tracks commit-level timing shifts across runs).

3. **Add `driveVoice()` to `adapters/chromium/driver.mjs`**:
   - Export `driveVoice(configPath, describe, run)` plus shared `emitEvent()`
     and `interfaceOf()` encapsulating config parsing, optional `openRoom()`
     startup/teardown, `open()` + `calibrate()`, `uploads: { capture }` binary
     PCM `writeWav()` handling, `{downlink_,}timestamps.json` output,
     `session.race()` error propagation, and deterministic cleanup.
   - Migrate `adapters/voice-webrtc-chrome/session.mjs` and
     `adapters/voice-webrtc-livekit/session.mjs` onto `driveVoice()`.

4. **Verify and update task scopes**:
   - Update `quest.toml` path scopes (`chromium-driver`, renamed
     `chromium-voice-track` unit test, `voice-webrtc-chrome`,
     `voice-webrtc-livekit-live`) and confirm `test_cache.py` passes with zero
     uncovered imports.
   - Add unit tests in `adapters/chromium/driver.test.mjs` covering
     `driveVoice()` error propagation, event logging, and `livekit.mjs` JWT
     minting / startup error paths.
   - Run `just check` and `just ci`.

## Hosts

- linux - Chromium two-netns A/V and Voice live tests run on Linux

## Related

- [Enforce complete component version pins across all A/V and Voice adapters](/quest/m0/complete-adapter-version-pinning.md) - also reports `livekit-client` versions in `webrtc-livekit-sfu` and `voice-webrtc-livekit`
- [Add post-launch conferencing AEC room stress suite](/quest/m3/conferencing-aec-stress-suite.md) - extends `openRoom()` for `voice-epoch-2`
