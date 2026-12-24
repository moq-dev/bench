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
The sender uses Pion GCC and its default pacer. Pion has no encoder,
so x264 starts at and never exceeds the runner's [shared demand](../../runner/README.md#bitrate-demand)
of 4 Mbit/s, beside 64 kbit/s Opus. GCC keeps its own limits.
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

## Audio playout

Pion ships no player, so two rows run this program. `--adapter` picks one, and nothing
else differs between them.

- **`webrtc-pion-p2p`** has no playout buffer. It plays Opus on arrival, serializes
  bursts at 48 kHz, and logs a new timestamp block when the audio device runs dry.
  Jitter and missing audio leave gaps. A deep queue leaves a backlog that lasts after
  the link recovers.
- **`webrtc-pion-mediasdk-p2p`** plays through the mixer of LiveKit's
  [media-sdk](https://github.com/livekit/media-sdk/blob/v0.1.2/mixer/mixer.go), which
  LiveKit SIP uses, unmodified and at its defaults. It starts with three 20 ms frames
  waiting, keeps the newest five, drops the oldest beyond that, and waits for three again
  after running dry. It plays silence when it has nothing, closes up over lost packets,
  and never stretches or makes up sound.

The mixer has its own 20 ms clock and returns audio without a source time. Its public
counters say which frame it just played, and the adapter checks the samples against the
frame it fed in, so a wrong time fails the run. The silence it plays is logged as audio
but has no source time. `playout` in the manifest counts played, dropped and silent frames.

## Video

Video uses Pion's H.264 depacketizer. The RTP marker closes a picture
without waiting for the next frame. Pion ships no video jitter buffer, so how long
a sequence gap waits is the adapter's choice, and both native WebRTC rows follow
one rule: wait only while a repair can still come. Pion's three requests are 100 ms
apart, so a gap waits 300 ms plus the round trip ICE last measured. That is less
than `moq play`'s 2 s, because QUIC keeps resending and Pion has stopped asking. A
repair releases the gap immediately.
Retransmissions that arrive after the receiver moves on are stale.

The bare str0m row presents video on decode. Pion’s shared FIFO pacer can
hold Opus behind a keyframe, and the audio device plays queued PCM at
48 kHz. Immediate display then lets video run ahead of the audio even on
Clean. Here early pictures wait for their audio buffer's playback time.
That keeps lip sync but also carries audio backlog into video latency.

Those starting timestamps give the tracks a common source origin even if a first packet is lost. Each queued PCM buffer keeps its
own playback time so later losses cannot shift earlier pictures. Late
pictures display immediately after decoding. The display holds its last
picture across gaps.

Both files are written on goroutines of their own. Pion times a packet's arrival when
the application reads it, so a receiver that waits for the disk looks to GCC like a
congested link. At 40 ms or more per picture, that took the estimate down to
0.1 Mbit/s on Clean ([#105](https://github.com/moq-dev/bench/issues/105)).

Both tracks are logged when they leave for the display and speaker. The
[runner](../../runner/README.md#presentation) adds the delay of both.
