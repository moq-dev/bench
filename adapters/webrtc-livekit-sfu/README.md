# LiveKit SFU

From the repository root on Linux, install the pinned browser driver and SDK
before starting the runner. The namespaces have no route for downloads. The
dev shell supplies Chromium and LiveKit Server.

```sh
nix develop --command bun install --cwd adapters/webrtc-livekit-sfu --frozen-lockfile
quest gate nix develop --command python3 -m runner .tmp/livekit --adapter webrtc-livekit-sfu --scenario low-bw
```

The peer role hosts the LiveKit server with a private room for each seed. Each
role runs one LiveKit client in its own Chromium. Stock ICE gives the impaired
client a single path, from `10.231.0.1` to the server's UDP port on
`10.231.0.2`. The other client stays inside the peer's namespace. The signaling
WebSocket crosses on a Unix socket in the control directory, so only media
sees the impairment. A reconnect on either side voids the run.

The publisher uses LiveKit's 180p, 360p and 720p H.264 presets with every
layer enabled. The [shared Chromium workers](../chromium/) inject the stamped
clip and capture decoded tracks. LiveKit announces video after the first
publisher RTP, so playback starts once both clients have joined. Capture is
ready before the subscriber joins, and attaches to each track as it is announced.

The server runs LiveKit's documented `room.sync_streams` option. By default it
sends audio and video in separate `msid` streams, and Chromium then never runs
WebRTC's lip sync. The option sets no playout delay.

Audio uses the SDK's defaults for a mono track, Opus with RED redundancy and DTX.
Chromium's stats name only the Opus inside RED, so `audio` in `adapter.json`
reports the codecs the SFU answered, in order, and how many packets the receiver
discarded as redundant.

The receiver negotiates mono Opus by removing the SDK's stereo request on
renegotiation. It captures for six seconds after the clip ends, since epoch 1's
deepest queue has delayed presentations by 5.2 seconds.

`adapter.json` combines both roles. The publisher reports its encodings,
negotiated RIDs and per-layer counters, and the peer asks the server's
RoomService which RIDs the track registered. The
[runner](../../runner/simulcast.py) judges them, including layers left dormant
by a narrow uplink. `receiver.presentation` holds the
[delays](../chromium/README.md) that place both tracks at the user. In sender
mode the byte count covers all three video layers and Opus, without resends. In receiver mode it
comes from the SFU's latest RTCP sender reports, which can lag the end of
playback. Missing reports invalidate the sample.

Chromium exposes interface addresses only with a device permission, and codec
implementation names only while capturing a device. The adapter grants the
microphone up front and opens an unpublished Chromium fake microphone for the
final stats read. The stamped WAV is the only published audio source.
