# LiveKit SFU Voice AI

The `webrtc-livekit-sfu` Voice row: a Chromium caller, a local `livekit-server` and a
Chromium agent, both on `livekit-client` defaults. Run from the repository root on Linux.

```sh
nix develop --command bun install --cwd adapters/voice-webrtc-livekit --frozen-lockfile
quest gate nix develop --command python3 -m unittest -v adapters/voice-webrtc-livekit/test_live.py
quest gate nix develop --command python3 -m runner.voice .tmp/livekit --adapter webrtc-livekit-sfu --profile aec
```

- **Media:** the SFU binds one UDP port on the agent's veth address, with ICE over TCP
  off. Only the caller's leg crosses the impaired veth.
- **Signaling:** a Unix socket in the control directory carries the caller's WebSocket,
  so it neither crosses nor pads the impaired link.
- **Options:** the SDK's Opus with RED, DTX, FEC and NACK stays on. `audioPreset` lowers
  its 48 kbit/s music default to the 32 kbit/s that every Opus row shares. The page removes
  the `stereo=1` that the SDK requests for mono tracks. The manifest reports the features
  found in both descriptions.
- **Max latency:** stock Chromium has no cap on its jitter buffer, so nothing enforces the
  scenario's budget and Chromium picks its own delay. The manifest reports `max_latency_ms` as
  `null`, beside the mean wait in the buffer over every 100 ms (`buffer_wait_ms`). The
  budget sweep would only repeat itself here, so the matrix leaves this row out of it.
- **Speaker:** the caller's track is tapped before the output device plays it, so the reply's
  timestamps add `AudioContext.outputLatency`, reported as `presentation.audio_output_ms`. In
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

`aec` replaces the synthetic microphone with a private PulseAudio server whose speaker
and microphone are pipes paced by [`device.py`](device.py):

```text
Chromium speaker -> tap (downlink.wav) -> room response + 80 ms -> + caller speech -> Chromium microphone
```

One clock drives both ends, so the acoustic delay is exact to the sample. Chromium opens
the microphone with the SDK's default echo cancellation, gain control and noise
suppression. The echo level follows the profile's ENR, using the grader's own calibration.
