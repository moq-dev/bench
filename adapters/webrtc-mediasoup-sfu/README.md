# mediasoup SFU

Run from the repository root on Linux. The dev shell supplies the [pinned
packages](package.nix) in `BENCH_MEDIASOUP_SFU` with install scripts disabled.
The [worker](worker.nix) is pinned separately in `MEDIASOUP_WORKER_BIN`.
Before the first capture, the runner bundles the current `peer.js` offline
into `.tmp/webrtc-mediasoup-sfu.js` with the pinned esbuild.

```sh
quest gate nix develop --command python3 -m runner .tmp/mediasoup --adapter webrtc-mediasoup-sfu --scenario low-bw
```

Each role runs its own headless Chromium with mediasoup-client on its end of
the [runner's veth](../../runner/README.md#adapter-contract). The peer role
also starts `sfu.mjs`, which binds one UDP transport on `10.231.0.2` for the
impaired leg and one on `127.0.0.1` for the unimpaired leg. Chromium's stock
ICE gathers only the veth address, so the unimpaired browser reaches
`127.0.0.1` from `10.231.0.2` without leaving its namespace. The browsers and
SFU signal through request and reply files in the control directory.

The [mediasoup demo](https://github.com/versatica/mediasoup-demo/blob/v3/app/src/RoomClient.js)
supplies the ladder, start bitrate, Opus options and Opus NACK on both legs. The
sender offers 180p, 360p and 720p H.264 encodings. Chromium controls the
sender rates and mediasoup selects the consumer layer. Opus uses the RFC 7587
two-channel RTP mapping with stereo disabled.

The [shared Chromium I/O module](../chromium/) injects the stamped clip and
captures decoded tracks. The sender waits for both legs to connect and for
the receiver to attach its capture. Capture continues for ten seconds plus any
requested playout floor after the last frame, beyond epoch 1's longest queue.

A fake microphone, opened after recording and never sent, makes Chromium name
its codec implementations. The
runner's namespace maps the user to root, so Chromium runs without its own
sandbox and loads only this page.

| `adapter.json` | Source |
| --- | --- |
| Codecs, backends, `ice_pair`, `encoded_bytes.up` | `getStats()`. Each pair must mirror the tuple the SFU selected |
| `encoded_bytes.down` | Payload of the SFU's consumer packets before link loss, without retransmissions |
| `peer.server_pid` | `worker.pid` identifies the mediasoup worker. The Node process that manages the router counts toward the peer endpoint. |
| `simulcast` | The sender's parameters, negotiated SDP and stats, plus `sfu_rids` from the SFU's producer |
| `consumer_layers` | Each layer switch by the SFU, timed in `CLOCK_MONOTONIC` ms. An entry without layers means none was sent |
| `sender`, `receiver` | Raw RTP streams, codecs, selected candidates and the SFU's tuple |
| `receiver.presentation` | The [delays](../chromium/README.md) that place both tracks at the user |
