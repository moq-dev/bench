# Chromium P2P

Run the runner and shaper in the same loopback-only Linux network namespace.
Chromium otherwise gathers additional host candidates and can select a
different local interface even for a loopback remote. Cache the verified
fixture before disconnecting from the network.

```sh
quest gate nix develop --command grader/stamp .tmp/cache-warmup
quest gate nix develop --command unshare -Un --map-current-user --keep-caps sh -ec '
  ip link set lo up
  exec python3 -m runner .tmp/chrome --adapter webrtc-chrome-p2p --scenario low-bw
'
```

The two RTCPeerConnections share a Chromium page and a monotonic clock.
Only the initiating peer gets a remote candidate. Its host candidate points
to the shaper, and the target learns a peer-reflexive return path. Chromium
can redact that peer-reflexive remote IP. The initiating peer must report
the full shaper address and both peers must report loopback socket binds.

The [shared Chromium I/O module](../chromium/) moves injection and
capture to separate workers. Both peers must be connected before playback.
The permission tracks stop before negotiation. Chromium redacts codec
implementation names without active capture, so the adapter briefly opens
a local microphone for the final stats read after recording has ended.
No permission track is sent.

Chromium chooses its own bitrate, frame rate and dimensions. In
`adapter.json`, `decoded_sizes` is the native width and height histogram
returned by the shared Y4M writer. Compare its total with `frames_decoded` to
check for capture loss. The `trace` array samples both peers every 500 ms
during playback and drain. It includes the selected pair's bandwidth
estimate and RTT, the video encoder target and limitation durations, and
per-track jitter buffer, drop and loss counters where exposed. WebRTC
stats use seconds and bits per second. `elapsed_ms` is relative to the
play request, and `bytesSent` is cumulative video payload.

`adapter.json` also retains the runtime negotiated format and audio/video SSRC
and MID association. Each trace point includes encoder QP totals, native frame
size, jitter target and emitted counts, and the audio playout counters exposed
by Chromium, including concealment and sample acceleration or deceleration.
