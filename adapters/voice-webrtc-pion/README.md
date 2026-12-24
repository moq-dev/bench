# Pion Voice AI

The `webrtc-pion-p2p` Voice row: a native Pion caller and a single-port Pion agent.
Run from the repository root. Warm the Go caches first: the namespaces have no route for
downloads, and compilation counts against the runner's startup window.

```sh
quest gate nix develop --command go test -C adapters/voice-webrtc-pion ./...
quest gate nix develop --command python3 -m unittest -v adapters/voice-webrtc-pion/test_live.py
quest gate nix develop --command python3 -m runner.voice .tmp/pion --adapter webrtc-pion-p2p --profile nat-rebind
```

- **Media:** the agent serves every session from one `ice.NewUDPMuxDefault` socket on
  the impairment endpoint. The caller gathers ordinary host candidates on its veth.
- **Signaling:** the offer and answer cross a Unix socket in the control directory, as
  one HTTP POST and its response. `connect_ms` starts at the offer and ends once DTLS connects.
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
- **Playout:** both ends hand packets to a 48 kHz output in order, on arrival when the queue is
  empty, and log when. The runner adds the caller's speaker.
  The queue drops its oldest packet beyond `max_latency`.
- **Rebind:** Pion reports a disconnect after its stock 5 s timeout. The caller then
  restarts ICE and gathers its new address. Speech in between is lost.
- **AEC:** Pion has no echo canceller, so the adapter rejects `aec`, which the matrix never schedules for it.
