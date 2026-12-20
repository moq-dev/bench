# mediasoup SFU

Use the Linux dev shell. Fetch the stamped fixture once with networking
enabled, then run the whole runner in a fresh loopback-only namespace.
Chromium can otherwise send ICE checks from another local interface.
The SFU, shaper and both browser contexts must share that namespace.

```sh
quest gate nix develop --command npm ci --prefix adapters/webrtc-mediasoup-sfu
quest gate nix develop --command grader/stamp .tmp/mediasoup-source
quest gate nix develop --command unshare -Urn sh -ec '
  ip link set lo up
  exec python3 -m runner .tmp/mediasoup-trial --adapter webrtc-mediasoup-sfu --scenario low-bw
'
```

The npm install downloads the mediasoup worker for the host platform.
The pinned Playwright browser comes from the flake. A fake microphone
unlocks codec stats in each context after the three-second playout drain
(two seconds of cellular-deep queue plus one second for transit and playout).
Opus uses the RFC 7587 two-channel RTP mapping with stereo disabled.
Only the stamped WAV and Y4M tracks are published.

The [mediasoup demo](https://github.com/versatica/mediasoup-demo/blob/v3/app/src/RoomClient.js) supplies the webcam ladder and codec options.
The sender offers 180p, 360p and 720p H.264 encodings. Chromium controls
the sender rates and mediasoup selects the consumer layer. Each peer
uses its own UDP-only WebRtcServer. Only the shaped leg receives the
shaper address in place of the server's ICE candidate. The server never
receives signaled browser candidates. Its ICE-lite agent learns the
return path from checks.

The sender counter sums all outbound RTP payloads. For the receiver,
mediasoup consumer traces count outgoing RTP payload before link loss.
The receiver records decoded frames as they arrive from
`MediaStreamTrackProcessor` and passes native I420 payloads to the shared
Python Y4M writer, which chooses the largest observed geometry and scales only
smaller layers per plane. It captures decoded mono audio frames at 48 kHz and
keeps an audio element playing so Chromium continues pulling the track. No
capture processing feeds back into the rate controller.
