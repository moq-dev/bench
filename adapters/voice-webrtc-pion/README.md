# Pion Voice AI

The `webrtc-pion-p2p` [Voice runner](../../runner/voice/README.md) row: a native Pion caller and a single-port Pion agent.
Run from the repository root. The runner builds the adapter before its first call.

```sh
quest gate nix develop --command go test -C adapters/voice-webrtc-pion ./...
quest gate nix develop --command python3 -m unittest -v adapters/voice-webrtc-pion/test_live.py
quest gate nix develop --command python3 -m runner.voice .tmp/pion --adapter webrtc-pion-p2p --profile nat-rebind
```

- **Media:** the agent serves every session from one `ice.NewUDPMuxDefault` socket on
  the impairment endpoint. The caller gathers ordinary host candidates on its veth.
- **Signaling:** each offer and answer cross the impaired veth in one HTTP POST and its
  response on a fresh TCP connection. `connect_ms` starts at the offer and ends once DTLS connects.
- **Stack:** `RegisterDefaultInterceptors` only. Pion enables NACK for video alone and
  has no bandwidth estimator by default, so lost Opus stays lost and the encoder targets
  32 kbit/s (RFC 7587 section 3.1.1) throughout. The manifest reports the negotiated SDP features.
- **Turn:** the agent replies once the caller's turn ends and any rotated address has
  recovered. The caller's microphone sends silence after its turn until both directions drain.
- **Reply:** the track takes each 20 ms chunk in real time, as it plays, so the synthesizer
  never runs ahead. `tts_handoff_ms` stamps each chunk as it enters the track, and the
  first stamp is the reply's origin.
- **Cold connect:** the caller speaks as it dials. Pion sends nothing before DTLS
  connects, so those words are lost.
- **Playout:** both ends hand packets to a 48 kHz output in order, holding until any
  requested `min_latency_ms` floor has elapsed (`0 ms` by default) and logging hand-off times.
  The agent's `received` keeps the arrivals. From Epoch 4 the agent logs only those, and the
  [harness](../../runner/voice/README.md#voice-timing) works out its playout. The runner adds the caller's
  [speaker delay](../../runner/voice/README.md#voice-timing).
  The queue has no skip ceiling; both endpoints report `max_latency_ms: null`.
- **Rebind:** In Epoch 3 the caller restarts ICE on an OS address change. From Epoch 4 on it waits for Pion to report the
  path disconnected, about 5 s later. Either way it gathers its new address, and speech in between is lost.
- **AEC:** Pion has no echo canceller, so the adapter rejects `aec`.
