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

The sender feeds stamped I420 frames and WAV samples into one video generator
and one AudioContext. Chromium chooses its own bitrate, frame rate and encoded
dimensions. The receiver samples the displayed video on presentation, renders
to a fixed 720p canvas and records Web Audio playout. The manifest includes
the final decoded dimensions because the canvas alone cannot prove resolution.
