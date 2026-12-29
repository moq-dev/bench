# Chromium P2P voice

Two headless Chromium peers hold one Opus call across the
[Voice AI runner](../../runner/voice/README.md). Each role
runs in its own network namespace, so the media veth is the only route. The
[shared driver](../chromium/) launches the browser.

```sh
quest gate nix develop --command python3 -m runner.voice .tmp/chrome \
  --adapter webrtc-chrome-tuned --profile nat-rebind
```

| | `webrtc-chrome-default` | `webrtc-chrome-tuned` |
| --- | --- | --- |
| SDP | Untouched | `audio/red` first, `useinbandfec=1`, audio NACK added |
| Jitter buffer | Chromium's own target | `jitterBufferTarget` at a requested positive `min_latency_ms` |
| Playout start | Immediate | After buffering that budget once |
| AEC microphone | `audio: true` (AEC3, noise suppression, gain control) | AEC3 only |

## Call

1. The agent gathers its host candidates and builds the offer before the caller dials, then announces its ICE socket and waits. The caller fetches the offer
   and posts the answer over HTTP on the same veth address and port as UDP.
2. The caller points the agent's host candidate at `--impairment-endpoint`.
   Any candidate outside the veth, or a second UDP one, voids the run.
3. Both sides wait up to 8 s for a full second of playout at the jitter
   buffer's target (`settle_ms`). On
   `cold-connect-*` the caller speaks as it dials instead, and Chromium drops what
   it says before the call connects.
4. The caller speaks, then the agent replies. In `aec` the agent talks first
   and the caller interrupts the policy's `far_lead_ms` after the reply is first
   heard.

When the address changes and Chromium disconnects, the caller restarts ICE in the background on its first `disconnected`
or `failed` event in any call. The agent listens for a restart offer until
hangup. Neither side knows when the link changes. The caller checks for
incoming RTP from the agent's continuously live microphone during the usual
end-of-turn tail. If the path has gone away before Chromium detects the loss,
the caller waits for traffic to resume before requesting the reply. A restart binds a new agent port, so `local` and `hop` describe the first
path and `hop_history` lists each one. `renegotiated` stays false only while
the media features are unchanged.

## Echo room

Chromium's canceller processes capture devices, never synthetic tracks. The
`aec` caller therefore uses the [shared echo room](../chromium/README.md#echo-room).
`room.gain` is the level it applied. `downlink.wav` is the render tap, not the
decoded track.

## Observations

- **`red`**: `getStats()` names the codec inside RED, never RED itself. The flag
  needs both descriptions to carry RED and the other end's to prefer it. Tuned
  calls also inspect Chromium's encoded-audio RTP boundary. The parser validates
  non-empty RFC 2198 redundant Opus blocks by their payload identity and
  timestamp offset, while recording empty padding packets, sequence gaps and
  the receiver's discard counters separately. A tuned call is void when a
  packet is malformed or fewer than half of its non-padding media packets carry
  valid redundancy. The transform forwards every encoded frame unchanged, but
  its observational worker is part of the tuned row's measured browser path.
  Stock calls do not attach that transform and report the negotiated RED feature
  from their live SDP descriptions.
- **`inband_fec`**: needs both descriptions and both live codecs to carry
  `useinbandfec=1`.
- **`dred`**: true when both descriptions carry a DRED parameter. The pinned
  Chromium has no DRED support, so it reads false.
- **`min_latency_ms` / `max_latency_ms`**: shipping Chromium has no playout cap,
  so both rows report `max_latency_ms: null` and late audio plays late.
  `min_latency_ms` reports the live `RTCRtpReceiver.jitterBufferTarget` readback
  (`jitter_buffer_target_ms` holds the raw readback and
  `jitter_buffer_target_delay_ms` holds the cumulative adaptive average from
  `getStats()`). Tuned sets `jitterBufferTarget` only when a positive
  `min_latency_ms` is requested (0 ms by default in voice epoch 2).
- **`buffer_wait_ms`**: the mean jitter buffer wait over every 100 ms. Tuned can
  exceed its target here: after a long blackout, retransmitted speech queues
  behind it and drains at about 40 ms/s.
- **`tts_handoff_ms`**: when the second half of each 20 ms reply chunk entered the agent's
  track, in real time. The first one is `first_audio`.
- **`connect_ms`**: ICE, DTLS and first playout, counted from when the caller
  requests the offer.
- **`red_media`**: live encoded-audio observations for RTP packets, padding,
  sequence continuity, valid RED packets and redundant blocks, paired with the
  final receiver counters.
- **`trace`**: both directions' RTP, loss, NACK, FEC and jitter buffer counters
  every 100 ms.
- **`presentation`**: `audio_output_ms` is `AudioContext.outputLatency`, added to
  the caller's timestamps because the track is tapped before the output device plays
  it. The echo room taps the device itself, so `aec` reports `device: "room"` and adds
  nothing. The agent has no speaker and logs [hand-off times](../../runner/voice/README.md#voice-timing).
- **Clocks**: each page maps itself to `CLOCK_MONOTONIC` over loopback and
  reports the round trip as `clock_rtt_ms`.
