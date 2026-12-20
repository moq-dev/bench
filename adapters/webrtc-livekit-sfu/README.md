# LiveKit SFU

From the repository root on Linux, install the pinned browser driver and SDK
before starting the runner. The dev shell supplies Chromium and LiveKit Server.

```sh
nix develop --command bun install --cwd adapters/webrtc-livekit-sfu --frozen-lockfile
quest gate nix develop --command python3 -m runner .tmp/livekit --adapter webrtc-livekit-sfu --scenario low-bw
```

Each seed starts a private room on loopback. The two LiveKit clients share
one Chromium page and clock, with separate bundled peer connections. ICE-lite
learns each client from its checks. Only the shaped client gets the shaper
address in place of the server's candidate. The adapter validates both selected
pairs and every media stream's transport before writing the manifest.

The publisher uses LiveKit's 180p, 360p and 720p H.264 presets. The receiver
records video presentations on a 720p I420 canvas and mono audio from an
AudioWorklet. Lower layers are expanded only for the fixed output canvas.
The sender byte count includes all three video layers and Opus. The receiver
byte count comes from the SFU's latest RTCP sender reports, which can lag
the end of playback. Missing reports invalidate the sample.

Chromium exposes codec implementation names only while capturing a device.
The adapter opens an unpublished Chromium fake microphone for the final stats
read after playout. The stamped WAV is the only published audio source.
