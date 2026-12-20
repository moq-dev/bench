# Pion WebRTC P2P

Run from the repository root. Warm the Go module and build caches before a
first capture so dependency downloads and compilation finish outside the
runner's 20-second readiness window.

```sh
quest gate nix develop --command go test -C adapters/webrtc-pion-p2p ./...
quest gate nix develop --command python3 -m unittest discover -s adapters/webrtc-pion-p2p
quest gate nix develop --command python3 -m runner .tmp/smoke --adapter webrtc-pion-p2p --scenario low-bw
```

The short test uses generated media and the real shaper. Both captures
require the shared benchmark lock. The runner diagnostic covers Clean and
both directions of low-bw across all three seeds.

Each peer owns one loopback UDP mux. Only the initiator gets a remote
candidate. The target learns the shaper's other socket through ICE.
The sender uses Pion GCC and its default pacer. The initial 2.5 Mbit/s
video and 64 kbit/s Opus settings come from the [runner calibration](../../runner/README.md#calibration-and-host-evidence).
The same x264 encoder consumes the live GCC estimate minus the audio budget
for every frame. The manifest includes the final encoder setting, GCC
statistics, TWCC report count and received RTP payload bytes.

The receiver reassembles H.264 with Pion SampleBuilder. Opus has no NACK.
It gets one TWCC interval (100 ms) of jitter buffering and one 20 ms PCM
buffer ahead of the 48 kHz playback clock. At each deadline, libopus
decodes that slot or conceals the loss. Late packets cannot delay later
slots. Only a device underrun starts another timestamp block. Video follows
the audio clock using the elapsed RTP time from the first video packet. The display
holds the last picture across gaps. Each decoded frame records the actual
presentation time, including decoder delays.
