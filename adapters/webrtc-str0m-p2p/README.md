# str0m P2P

Build before starting the [runner](../../runner/README.md). Its namespaces
have no route for crate downloads, and a cold Cargo build would exceed the
startup deadline.

```sh
quest gate nix develop --command cargo build --locked --release --manifest-path adapters/webrtc-str0m-p2p/Cargo.toml
quest gate nix develop --command python3 -m runner .tmp/str0m --adapter webrtc-str0m-p2p --scenario low-bw
```

One process runs per role. The impaired role makes the offer in both modes.
Each role binds one UDP socket on its `veth` address and advertises it as an
ordinary host candidate in the SDP exchanged through the control directory.
Both report their selected ICE pair.

The sender plays the stamped epoch-1 inputs from one clock. The initial
and desired rates use the runner's upper calibration point of 4 Mbps for
video and 64 kbps for mono Opus. The str0m TWCC estimate up to that demand,
less resent packets and the audio allocation, drives live x264 ABR and VBV
reconfiguration.
str0m has no encoder, so dividing its estimate is the application's job. Resent
packets come out of it too, so the encoder gets the share of the last second's
payload that was not resent, and never less than half, as in
[libwebrtc](https://webrtc.googlesource.com/src/+/refs/heads/main/modules/video_coding/fec_controller_default.cc).
str0m sends padding and probes as RTX, so they count as resent.
x264 runs one thread, since it otherwise cuts each frame into a slice per host core.
str0m owns the packet queue, pacing and retransmissions. Both roles run
video codecs on their own thread, so a slow frame cannot delay Opus packets. Another
thread writes the recorded pictures, so a slow disk cannot delay the next one.

On a video gap the receiver requests a keyframe over RTCP unless the new
frame already is one. The sender serves PLI or FIR with an IDR on the next
input frame.

Both native WebRTC stacks wait only while a repair can still come. For video that is
str0m's own rule: up to five requests a round trip apart, then three round trips.

## Playout

str0m ships no player, so two rows run this program. `--adapter` picks one.

- **`webrtc-str0m-p2p`** has no playout buffer. PCM plays on arrival, in order at 48 kHz,
  starting a new timestamp block when the queue runs dry. A deep queue leaves a backlog
  that lasts after the link recovers. Each decoded picture shows immediately.
- **`webrtc-str0m-neteq-p2p`** plays through [neteq](https://crates.io/crates/neteq), a
  port of WebRTC's NetEq, unmodified and at its defaults with its own Opus decoder. It
  adapts its delay, speeds up and slows down, and makes up sound for what is missing.
  Each picture waits until NetEq plays the audio of its source time.

Nothing resends Opus, so the bare row sets str0m's audio reordering size to 1, where
the default holds 15 packets behind a lost one. The NetEq row sets 0, because NetEq
expects packets as they arrive and orders them itself.

Everything is logged at hand-off. The [runner](../../runner/README.md#presentation) adds the
display and speaker delay. A thread takes 10 ms from NetEq every 10 ms, as a sound card
would, and logs all of it. NetEq names the source time of each piece, stretched or
made up ones included. `playout` in the manifest has NetEq's statistics and each change
of what it was doing, as an output sample and an operation (`Expand` is made up).

The capture includes three seconds of drain time for the two-second deep
queue and one second of retransmissions.
The byte counts cover access units offered to str0m and depacketized at
the receiver. Annex B start codes can differ after packetization.

### Made-up audio

The grader never sees which audio was made up. In every row it credits any 10 ms that
correlates with the source by at least 0.5. NetEq repeats the last pitch period, so some
made-up speech passes: 32 to 41% of the lost audio at 5% random loss of the benchmark's
clip, 20% when packets are lost three at a time and 11% for ten. Missed audio around the
gaps outweighs it, so coverage still came out below the share of packets received.

Chrome's row gets the same credit, because Chrome's player is NetEq too. The crate's
[parity harness](https://github.com/security-union/videocall-rs/tree/main/neteq/parity)
ran WebRTC's C++ NetEq beside this version, with its own decoder, on that clip with five
loss patterns, each with and without 60 ms of jitter. Every sample was identical.
