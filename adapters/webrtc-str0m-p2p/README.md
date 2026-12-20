# str0m P2P

Build before starting the [runner](../../runner/README.md) so a cold
Cargo build stays outside the adapter startup deadline.

```sh
quest gate nix develop --command cargo build --locked --release --manifest-path adapters/webrtc-str0m-p2p/Cargo.toml
quest gate nix develop --command python3 -m runner .tmp/str0m --adapter webrtc-str0m-p2p --scenario low-bw
```

The shaped peer makes the offer in both modes. It publishes no candidate.
The answer advertises only the shaper. The offerer connects its UDP socket
to that endpoint and the answerer learns the return path from ICE checks.
The offerer's selected ICE stats supply the manifest pair.

The sender plays the stamped epoch-1 inputs from one clock. The initial
and desired rates use the runner's upper calibration point of 4 Mbps for
video and 64 kbps for mono Opus. The str0m TWCC estimate up to that demand,
less the audio allocation, drives live x264 ABR and VBV reconfiguration.
str0m owns the packet queue, pacing and retransmissions.

On a video gap the receiver requests a keyframe over RTCP unless the new
frame already is one. The sender serves PLI or FIR with an IDR on the next
input frame. The receiver presents each decoded frame immediately. PCM buffers play
in order at 48 kHz, starting a new timestamp block when the queue runs dry.
The capture includes three seconds of drain time for the two-second deep
queue and the retransmission allowance used by moq-shaper's WebRTC test.
The byte counts cover access units offered to str0m and depacketized at
the receiver. Annex B start codes can differ after packetization.
