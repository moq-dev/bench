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
video codecs on their own thread, so a slow frame cannot delay Opus packets.

On a video gap the receiver requests a keyframe over RTCP unless the new
frame already is one. The sender serves PLI or FIR with an IDR on the next
input frame.

str0m ships no player, so the adapter supplies the same small playout buffer as the
[Pion row](../webrtc-pion-p2p/), with the same rule and test cases. Pictures follow it too.
Both tracks are logged at hand-off. The [runner](../../runner/README.md#presentation) adds the
display and speaker delay.

Both native WebRTC rows wait only while a repair can still come. For video that is
str0m's own rule: up to five requests a round trip apart, then three round trips.
Nothing resends Opus, so the adapter sets str0m's audio reordering size to 0, where
the default holds 15 packets behind a lost one, and the playout buffer orders them.

The capture includes three seconds of drain time for the two-second deep
queue and one second of retransmissions.
The byte counts cover access units offered to str0m and depacketized at
the receiver. Annex B start codes can differ after packetization.
