# Pion WebRTC P2P

Run from the repository root. Warm the Go module and build caches before a
first capture. The namespaces have no route for dependency downloads, and
compilation counts against the runner's startup window.

```sh
quest gate nix develop --command go test -C adapters/webrtc-pion-p2p ./...
quest gate nix develop --command python3 -m unittest discover -s adapters/webrtc-pion-p2p
quest gate nix develop --command python3 -m runner .tmp/smoke --adapter webrtc-pion-p2p --scenario low-bw
```

The short test uses generated media and the real impaired link. Both captures
require the shared benchmark lock. The runner diagnostic covers Clean and
both directions of low-bw across all three seeds.

One process runs per role. The impaired role offers, both exchange complete
descriptions through the control directory, and stock ICE selects the `veth`
addresses. The sender also publishes its randomized starting RTP timestamps
there, as RTSP does in RTP-Info.
The sender uses Pion GCC and its default pacer. The initial 2.5 Mbit/s
video and 64 kbit/s Opus settings come from the [runner calibration](../../runner/README.md#calibration-and-host-evidence).
GCC's estimate covers RTP headers and resent packets, and Pion leaves dividing it
to the application. For every frame the x264 encoder gets that estimate less the
last second's header rate, the share of payload that was resent (at most half) and
the audio budget, as in
[libwebrtc](https://webrtc.googlesource.com/src/+/refs/heads/main/modules/video_coding/fec_controller_default.cc).
It runs one thread, because x264 otherwise cuts each frame into a
slice per host core and the packet count grows with the machine. Pion's GCC
remembers only its last 250 packets, so that made it lose track of a full queue
([#105](https://github.com/moq-dev/bench/issues/105)). The manifest includes the final encoder setting, GCC
statistics, TWCC report count and received RTP payload bytes.

Lost video is resent over RTX, as with Pion's default codecs. Without it, SRTP
discards repeated copies as replays, and GCC counts them as lost. On a link with
5% loss it then saw 19.5% and fell to its floor. Pion's GCC gives its pacer no
writer for the RTX stream ([pion/interceptor#406](https://github.com/pion/interceptor/issues/406)),
so `estimator` adds the stream through the public `AddStream`. Estimation and
pacing stay Pion's own.

Pion also never learns that RTX filled a gap
([pion/interceptor#320](https://github.com/pion/interceptor/issues/320)), and by
default repeats each request until the packet leaves its history, up to 14 times
at 5% loss. The adapter sets Pion's `GeneratorMaxNacksPerPacket` option to 3, because
each further request costs another copy of a packet that mostly arrived.

Pion ships no player, so the adapter supplies the smallest one an application
would, the same as in the [str0m row](../webrtc-str0m-p2p/). It uses the numbers of
[LiveKit SIP's mixer](https://github.com/livekit/media-sdk/blob/f4ff9a46ad4010886cec8ff3a0e347169095fbd6/mixer/mixer.go),
a deployed Pion application, unchanged:

- Audio starts 60 ms after its first packet, and again after running dry.
- At most 100 ms may wait. Past that the oldest is dropped, so audio catches up.
- A lost packet leaves its own 20 ms gap. Nothing is concealed or stretched.
- A picture shows when the audio of its source time plays, or at once when no
  audio is there to follow.

LiveKit's buffer closes up over a loss. Here later audio stays on time, as in
`moq play` and Chrome. [`native-playout.json`](../native-playout.json) holds the
cases both rows test, and `playout` in the manifest counts what was dropped, late and refilled.

Video uses Pion's H.264 depacketizer. The RTP marker closes a picture
without waiting for the next frame. Pion ships no video jitter buffer, so how long
a sequence gap waits is the adapter's choice, and both native WebRTC rows follow
one rule: wait only while a repair can still come. Pion's three requests are 100 ms
apart, so a gap waits 300 ms plus the round trip ICE last measured. That is less
than `moq play`'s 2 s, because QUIC keeps resending and Pion has stopped asking. A
repair releases the gap immediately.
Retransmissions that arrive after the receiver moves on are stale.

The sender's starting timestamps give both tracks a common source origin even if a
first packet is lost. Late pictures display immediately after decoding. The display
holds its last picture across gaps.

Both tracks are logged when they leave for the display and speaker. The
[runner](../../runner/README.md#presentation) adds the delay of both.
