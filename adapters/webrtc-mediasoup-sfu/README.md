# mediasoup SFU

Run from the repository root. Install the pinned packages first, because the
runner only bundles `peer.js` from them, once before the first capture. The install runs no scripts, so it
does not download mediasoup's prebuilt worker. The [flake](worker.nix) pins that release
by hash and names it in `MEDIASOUP_WORKER_BIN`.

```sh
quest gate nix develop --command npm ci --prefix adapters/webrtc-mediasoup-sfu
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
supplies the ladder, Opus options and Opus NACK on both legs. Its start
bitrate is left out, so Chromium ramps up from its own initial estimate. The
sender offers 180p, 360p and 720p H.264 encodings. Chromium controls the
sender rates and mediasoup selects the consumer layer. Opus uses the RFC 7587
two-channel RTP mapping with stereo disabled.

The [shared Chromium I/O module](../chromium/) injects the stamped clip and
captures decoded tracks. The sender waits for both legs to connect and for
the receiver to attach its capture. Capture continues for three seconds after
the last frame, beyond epoch 1's longest queue.

Fake devices reveal the real host candidates before negotiation and unredact
codec implementation names after recording. Neither track is ever sent. The
runner's namespace maps the user to root, so Chromium runs without its own
sandbox and loads only this page.

| `adapter.json` | Source |
| --- | --- |
| Codecs, backends, `ice_pair`, `encoded_bytes.up` | `getStats()`. Each pair must mirror the tuple the SFU selected |
| `encoded_bytes.down` | Payload of the SFU's consumer packets before link loss, without retransmissions |
| `simulcast` | The sender's parameters, negotiated SDP and stats, plus `sfu_rids` from the SFU's producer |
| `consumer_layers` | Each layer switch by the SFU, timed in `CLOCK_MONOTONIC` ms. An entry without layers means none was sent |
| `sender`, `receiver` | Raw RTP streams, codecs, selected candidates and the SFU's tuple |
| `receiver.presentation` | The [delays](../chromium/README.md) that place both tracks at the user |
