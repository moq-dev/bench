# LiveKit SFU Voice AI

The `webrtc-livekit-sfu` [Voice runner](../../runner/voice/README.md) row uses a Chromium caller, a local `livekit-server`
and a Chromium agent, both on `livekit-client` defaults. The dev shell supplies
the same [pinned SDK](../webrtc-livekit-sfu/client.nix) as the A/V row through
`BENCH_LIVEKIT_CLIENT`. Run from the repository root on Linux.

```sh
quest gate nix develop --command python3 -m unittest -v adapters/voice-webrtc-livekit/test_live.py
quest gate nix develop --command python3 -m runner.voice .tmp/livekit --adapter webrtc-livekit-sfu --profile aec
```

- **Media:** the SFU binds one UDP port on the agent's veth address, with ICE over TCP
  off. Only the caller's leg crosses the impaired veth.
- **Signaling:** the caller's WebSocket reaches the SFU across the impaired veth, including
  on reconnect. The local agent connects on loopback. Synthetic microphones load their WAV
  before joining. The AEC caller receives its audio from the shared echo room.
- **Options:** the SDK's Opus with RED, DTX, FEC and NACK stays on. `audioPreset` lowers
  its 48 kbit/s music default to the 32 kbit/s that every Opus row shares. The page removes
  the `stereo=1` that the SDK requests for mono tracks. The manifest reports the features
  found in both descriptions.
- **Max latency:** stock Chromium has no cap on its jitter buffer, so nothing enforces the
  scenario's budget and Chromium picks its own delay. The manifest reports `max_latency_ms` as
  `null`, beside the mean wait in the buffer over every 100 ms (`buffer_wait_ms`).
- **Speaker:** the caller's track is tapped before the output device plays it, so the reply's
  timestamps add `AudioContext.outputLatency`, reported as `presentation.audio_output_ms`
  ([Voice timing](../../runner/voice/README.md#voice-timing)). In
  `aec` the tap is the room's own device and `presentation` is `{"device": "room"}`. The agent
  has no speaker and adds nothing. Outside `aec`, the pages cannot reach the host's sound card.
- **Turn:** the caller speaks once each side has received the other's silent microphone.
  The agent replies once the turn ends and any rotated address has recovered. In `aec` the
  agent speaks first, and the caller interrupts `far_lead_ms` after the speaker plays the
  reply.
- **Reply:** the track takes each 20 ms chunk in real time, as it plays, so the synthesizer
  never runs ahead. `tts_handoff_ms` stamps each chunk as it enters the track, and the
  first stamp is the reply's origin.
- **Cold connect:** the caller speaks as it joins. The SDK sends nothing before its
  connection is up, so those words are lost.
- **Rebind:** the SDK resumes its session with an ICE restart. The SFU's log supplies the
  caller's address history.

## Echo cancellation

`aec` replaces the synthetic microphone with the [shared echo room](../chromium/README.md#echo-room).
Chromium opens it with the SDK's default echo cancellation, gain control and noise suppression.
The staged Epoch 4 manifest keeps the complete `MediaStreamTrack.getSettings()` object, including
`voiceIsolation`, so changes in the browser's capture path remain visible. Its `far_lead_ms` check
uses the first audible sample in the room's downlink timeline. The SFU hand-off timestamp is recorded
separately and is not used as the acoustic onset. The Epoch 4 diagnostic capture measured the caller
with `aec_mode: browser-default`, `echoCancellation: true`, `noiseSuppression: true`,
`autoGainControl: true`, 48 kHz mono, 34.8 dB ERLE, 41.2% WER, and 88.9% entity accuracy.
Issue [#250](https://github.com/moq-dev/bench/issues/250) remains open and is a required
pre-cutover diagnosis in [Verify and cut over to Voice Epoch 4](/quest/m3/verify-voice-epoch-4.md).
The historical Epoch 1
comparison does not identify a LiveKit-specific root cause. Chrome and LiveKit shared the 0 dB
echo-to-near ratio, 1000 ms lead, and browser AEC3 family, yet LiveKit produced 107% WER and 0%
key-entity accuracy while Chrome was materially better. Replaying the staged row with a -6 dB ratio,
a 1500 ms lead, and the actual room onset reduced WER to 41.2% and raised entity accuracy to 88.9%,
with the full capture settings recorded above. That is calibration evidence, not a causal explanation
of the Chrome-versus-LiveKit gap. The remaining error and the old/new timing signals stay visible so
the issue can be diagnosed without closing it by assertion.
