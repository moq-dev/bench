# MoQ JS Relay

Run from the repository root on an idle benchmark host.

```sh
quest gate nix develop --command python3 -m runner .tmp/js-relay --adapter moq-js-relay --scenario low-bw
```

The [runner](../../runner/README.md) owns stamping, shaping, validation and
grading. This diagnostic checks three Clean seeds before the two impaired
directions. It cannot publish an index.

The shell supplies the MoQ source, libav assets, relay and revision from
one flake input. Each invocation stages the upstream browser benchmark
workspace in a temporary directory, installs its frozen Bun dependencies
and bundles the adapter as its media page. The first run needs registry
access unless the packages are cached.

Two headless Chromium instances use separate profiles. The driver pins the
relay's ephemeral certificate on both legs and checks each established
WebTransport against Chromium's DevTools network events. WebSocket and
redial events void the run. Chromium needs the WebTransportStats feature
used by MoQ's browser benchmark so the publisher's allocator receives
QUIC send estimates. A session without estimates fails.

The publisher feeds timestamped I420 frames and mono PCM blocks from one
origin. Three on-demand H.264 renditions cap pixel count at full, quarter
and sixteenth size. MoQ chooses the coded dimensions, bitrate and active
layers. The Opus encoder targets 64 kbps. The player uses automatic delay
and selection. Its canvas is recorded at every paint on a 720p surface.
The WebAudio tap records contiguous device-rate PCM, including silence,
from the source origin through the player's delay and stretch allowance.
FFmpeg converts the captures to the grader's Y4M and 48 kHz WAV formats.

Sender bytes sum the on-demand encoder counters. Receiver bytes come from
the isolated relay's subscriber payload counter, which includes MoQ catalog
and media framing. This conservatively raises the anti-bypass denominator.
The manifest includes layer catalogs, estimated send rates in bits per
second, actual paint counts by height and audio playout statistics.
Playout `gaps` list each run of samples the player's render worklet owed
and did not supply after the origin, in milliseconds of capture time.
Automatic time stretching appears only in `accelerated_ms`.
Encoder and decoder names identify the observed WebCodecs APIs. Chromium
does not expose their underlying codec library through those APIs.
