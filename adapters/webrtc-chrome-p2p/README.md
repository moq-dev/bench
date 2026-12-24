# Chromium P2P

Run from the repository root. Enter the dev shell once first so it is built
before a capture.

```sh
quest gate nix develop --command python3 -m runner .tmp/chrome --adapter webrtc-chrome-p2p --scenario low-bw
```

Each role runs its own headless Chromium on its end of the
[runner's veth](../../runner/README.md#adapter-contract). The impaired role
offers in both modes. Peers exchange complete descriptions as files in the
control directory, and stock ICE selects the two veth addresses. The page
reaches its script, media and signaling only over its own namespace's
loopback, which ICE never gathers.

Codec preferences keep H.264 with RTX and Opus. The bitrate, frame rate,
dimensions, pacing and SDP are Chromium's own.

The [shared Chromium I/O module](../chromium/) injects the stamped clip and
captures decoded tracks. The sender waits for both peers to connect and for
the receiver to attach its capture. It publishes `origin.json` as frame zero
starts. Capture continues for three seconds after the last frame, beyond
epoch 1's longest queue.

Fake devices serve two purposes. Opening one before negotiation reveals the
real host candidates instead of mDNS names. Chromium also redacts codec
implementation names without an active device, so the page opens a microphone
for the final stats read, after recording. Neither track is ever sent. The
runner's namespace maps the user to root, so Chromium runs without its own
sandbox and loads only this page.

All observations in `adapter.json` come from `getStats()`, apart from the
version printed by the browser binary, the presentation delays and the `decoded_sizes` histogram of
captured frames. `sender` and `receiver` hold each role's RTP streams,
codecs and selected candidates, plus a `trace` every 500 ms with the
bandwidth estimate, encoder target, resolution limits, jitter buffer and
concealment counters. `elapsed_ms` starts once signaling completes.
`receiver.presentation` holds the [delays](../chromium/README.md) that place
both tracks at the user.
