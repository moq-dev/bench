# [M] Unify browser Voice session driver, audio track worker, and LiveKit launcher

## Goal

Give Voice browser adapters the same thin-driver structure A/V browser rows
already use by extracting one `driveVoice()` session host in
`adapters/chromium/driver.mjs`, promoting the off-main-thread 10 ms Voice audio
track worker into `adapters/chromium/voice-track.mjs` for both Chrome and
LiveKit Voice rows, and consolidating `livekit-server` startup and JWT minting
across A/V and Voice into one `adapters/chromium/livekit.mjs` module — without
altering any published epoch-1 manifest, capture plane, or anti-bypass check.

## Plan

Verified adapter duplication across `adapters/chromium/`, `adapters/webrtc-livekit-sfu/`,
`adapters/voice-webrtc-chrome/`, `adapters/voice-webrtc-livekit/`, and
`adapters/voice-moq-js/`:

- **Two-language LiveKit SFU launcher**: `adapters/webrtc-livekit-sfu/run`
  (Python) and `adapters/voice-webrtc-livekit/session.mjs` (Node.js) both
  generate a 32-byte key, mint HS256 JWT tokens, serialize a `livekit-server`
  config, spawn `livekit-server`, scan logs for `"starting LiveKit server"`,
  parse its runtime version, and drain/kill the server process. Both LiveKit
  browser pages (`adapters/webrtc-livekit-sfu/room.js` and
  `adapters/voice-webrtc-livekit/page.mjs`) also duplicate the same
  `RTCPeerConnection` subclass that strips `;stereo=1` on
  `setLocalDescription` so received audio stays mono for the shared 48 kHz
  track processor.
- **Duplicated Voice audio track pacing & speaker capture**:
  `adapters/voice-webrtc-chrome/track.mjs` runs 10 ms
  `MediaStreamTrackGenerator` live-mic/TTS pacing (silence until speech starts,
  20 ms chunk hand-off timestamps) and `MediaStreamTrackProcessor` 48 kHz mono
  capture inside a dedicated Worker. `adapters/voice-webrtc-livekit/page.mjs`
  (`microphone()`, `listen()`, `record()`) duplicates the same generator,
  processor, `AudioContext.outputLatency` validation, and `'capture'` HTTP PCM
  upload on the main page event loop alongside signaling and `getStats()`.
- **No shared Voice equivalent of A/V `drive()`**: `adapters/chromium/driver.mjs`
  gives A/V browser rows (`webrtc-chrome-p2p`, `webrtc-mediasoup-sfu`,
  `moq-js-relay`) a shared `drive()` host, whereas
  `adapters/voice-webrtc-chrome/session.mjs`,
  `adapters/voice-webrtc-livekit/session.mjs`, and
  `adapters/voice-moq-js/caller.mjs` each re-implement config loading,
  optional `openRoom()` AEC lifecycle, `open()` + `calibrate()`, monotonic
  JSONL `events_out` emission, `interfaceOf(ip)` resolution, WAV/timestamp
  saving, and `session.race()` teardown. `adapters/voice-moq-js/caller.mjs`
  also base64-encodes its captured speaker PCM inside the `page.evaluate` JSON
  result instead of streaming binary PCM through `driver.mjs`'s HTTP `uploads`.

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
     `webrtc-mediasoup-sfu/run` while preserving `server_pid`, `versions.livekit`,
     veth/loopback candidate checks, and peer-outlives-impaired ordering.
   - Share the mono-Opus `RTCPeerConnection` SDP helper between
     `adapters/webrtc-livekit-sfu/room.js` and
     `adapters/voice-webrtc-livekit/page.mjs` via `adapters/chromium/webrtc-stats.mjs`
     (keeping it strictly minimal and noting the upstream SDK renegotiation
     behavior).

2. **Promote `adapters/chromium/voice-track.mjs` and shared Voice audio helpers**:
   - Move `adapters/voice-webrtc-chrome/track.mjs` (and its test
     `track.test.mjs`) to `adapters/chromium/voice-track.mjs` (served
     automatically by `adapters/chromium/driver.mjs:open()`).
   - Add shared `voiceSource()`, `voiceCapture()`, and `uploadVoiceCapture()`
     (validating `AudioContext.outputLatency` when playing to a speaker,
     computing `recording(blocks, origin)` from `audio.mjs`, shifting capture
     timestamps, and uploading PCM via HTTP `'capture'`) in
     `adapters/chromium/media.mjs` (or `adapters/chromium/voice-media.mjs`).
   - Migrate both `adapters/voice-webrtc-chrome/peer.js` and
     `adapters/voice-webrtc-livekit/page.mjs` onto the shared worker and upload
     helpers so LiveKit Voice paces and captures audio off the main event loop
     identically to Chrome WebRTC Voice.

3. **Add `driveVoice()` to `adapters/chromium/driver.mjs`**:
   - Export `driveVoice(configPath, describe, run)` plus shared `emitEvent()`,
     `interfaceOf()`, and WAV/timestamp writers encapsulating config parsing,
     optional `openRoom()` startup/teardown, `open()` + `calibrate()`,
     `uploads: { capture }` binary PCM handling (writing `audio.wav` or
     `downlink.wav`, or raw PCM when caller resamples), `session.race()` error
     propagation, and deterministic cleanup.
   - Migrate `adapters/voice-webrtc-chrome/session.mjs`,
     `adapters/voice-webrtc-livekit/session.mjs`, and
     `adapters/voice-moq-js/caller.mjs` onto `driveVoice()`.
   - Update `adapters/voice-moq-js/page.js` and `caller.mjs` to stream speaker
     PCM through `uploads` instead of returning a base64 string through
     `page.evaluate`, preserving the exact speaker sample rate, `SpeakerClock`
     marks, and `downlink.wav` output.

4. **Verify and update task scopes**:
   - Update `quest.toml` path scopes (`chromium-driver`, renamed
     `chromium-voice-track` unit test, `voice-webrtc-chrome`,
     `voice-webrtc-livekit-live`, `voice-moq-js`) and ensure `test_cache.py`
     passes with zero uncovered imports.
   - Add unit tests in `adapters/chromium/driver.test.mjs` covering
     `driveVoice()` error propagation, event logging, and `livekit.mjs` JWT
     minting / startup error paths.
   - Run `just check` and `just ci`.

## Hosts

- linux - Chromium two-netns A/V and Voice live tests run on Linux

## Related

- [Unify Python adapter CLI contracts, control IPC, and MoQ helper modules](/quest/m3/unify-python-adapter-contracts.md) - shares `voice-moq-js/run` and `webrtc-livekit-sfu/run` Python launcher cleanup
- [Enforce complete component version pins across all A/V and Voice adapters](/quest/m0/complete-adapter-version-pinning.md) - also reports `livekit-client` versions in `webrtc-livekit-sfu` and `voice-webrtc-livekit`
- [Add post-launch conferencing AEC room stress suite](/quest/m3/conferencing-aec-stress-suite.md) - extends `openRoom()` and `voice-moq-js/page.js` room transforms for `voice-epoch-2`
