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

The receiver plays Opus on arrival. It serializes bursts at 48 kHz and
logs a new timestamp block when the audio device runs dry. Missing audio
leaves a gap. A deep queue can leave a backlog even after the link recovers.

Video uses Pion's H.264 depacketizer. The RTP marker closes a picture
without waiting for the next frame. Sequence gaps allow one NACK interval
plus the longest epoch round trip for repair. Early pictures wait for the
corresponding playback time on the audio device, using elapsed RTP time
from each track's randomized starting timestamp. Playback times are stored
per audio buffer so a later loss cannot shift earlier pictures. A late
picture displays immediately after decoding. The display holds its last picture across gaps.
