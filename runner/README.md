# A/V runner

Run from the repository root on a dedicated benchmark host. The full command
requires all nine executables listed in [the registry](matrix.py). They ship
in the adapter quests. The host must support distinct loopback binds on
127.0.0.1 and 127.0.0.2. Linux has these by default.

```sh
quest gate nix develop --command python3 -m runner runs/1/new-run
quest gate nix develop --command python3 -m runner .tmp/smoke --adapter webrtc-chrome-p2p --scenario low-bw
```

The destination must be new. Either filter makes a diagnostic run, which
includes Clean and never writes an index. The runner holds an exclusive
host lock through grading and publication. A failed seed stops the entire
invocation. Start over with a fresh matrix.

## Adapter contract

Install an executable at `adapters/<row>/run`. The runner invokes it once
per seed with the following arguments. All file paths are absolute.

| Argument | Contract |
| --- | --- |
| `--mode sender\|receiver` | Which peer connects to the shaper |
| `--input-video`, `--input-audio` | Read-only stamped Y4M and WAV. Play both in real time from a shared monotonic origin |
| `--output-video`, `--output-audio`, `--timestamps-out` | Presentations, including gaps and repeats, per the [grader contract](../grader/README.md) |
| `--shaper-addr -` | Read the only remote IP:port for the shaped peer from stdin after announcing the target |
| `--manifest-out` | Write the JSON observations below |

1. Bind the target (other peer, SFU or relay) to an ephemeral UDP port
   on 127.0.0.1. Within the upstream audio-quality driver's 20-second
   startup allowance, write its actual `127.0.0.1:port` followed by LF to
   stdout and flush. The runner closes this pipe after that line. Direct
   all logs and child output to stderr.
2. Read one line from stdin. The runner starts the shaper only after
   target readiness and returns the shaper's bound `127.0.0.2:port`.
3. Connect from an ephemeral port on 127.0.0.1. For ICE, advertise only
   the shaper to the initiating peer and withhold the initiator's direct
   candidates from the target so it learns a peer-reflexive address.

Disable fallback paths and reject renegotiations that leave this contract.
For a relay the other leg connects directly. For receiver mode, the receiver
initiates the connection and media flows back through the shaper. Start
promptly since steps run from shaper bind. Exit zero only after closing
the capture and all child processes. Clean uses sender mode except that
MoQ JS Direct also runs receiver mode to test its reversed media pipeline.

Populate `adapter.json` from session metrics or selected ICE stats. An
example of the shape for a browser P2P run follows. All values, including
the remote socket, must reflect the actual run. Copying command arguments
into a manifest cannot establish the selected path.

```json
{
  "adapter": "webrtc-chrome-p2p", "mode": "sender",
  "topology": "p2p", "transport": "webrtc-udp",
  "video_codec": "h264", "audio_codec": "opus",
  "encoder": "VideoToolbox", "decoder": "VideoToolbox",
  "ice_pair": {"local": "127.0.0.1:43127", "remote": "127.0.0.2:48430"},
  "versions": {"chromium": "145.0.7632.6"},
  "encoded_bytes": {"up": 1593224}
}
```

MoQ uses `hop` in place of `ice_pair`. Only WebTransport may omit
`hop.local` because the browser API does not expose the local socket.
Supply exact component versions or full git revisions for the registry's
components. Both MoQ components must match the flake lock. Versions must
remain constant across all seeds and scenarios for a row. Additional
diagnostics are preserved. The runner can check consistency with independent
shaper counters and grader measurements. Adapter reviews must still verify
the origin of runtime observations.

Chromium WebRTC adapters must include the native `decoded_sizes` histogram
returned by [the track writer](../adapters/chromium/), for example
`{"640x360": 30, "1280x720": 270}`. Counts must cover every captured frame.
They must match the per-frame sizes in `timestamps.json` for each resolution,
warmup included. The runner applies the same check to any adapter that
reports the histogram.

### Simulcast and ABR ladders

[`simulcast.py`](simulcast.py) requires SFU rows to report a `simulcast` object
read from the live sender and SFU. One of its three rungs looks like this:

```json
{
  "encodings": [{"rid": "q", "active": true, "scale_resolution_down_by": 4}],
  "sdp_rids": ["q"],
  "sdp_video_codecs": ["h264"],
  "sfu_rids": ["q"],
  "layers": [{
    "rid": "q", "active": true, "codec": "video/h264", "encoder": "OpenH264",
    "frames_sent": 300, "bytes_sent": 187500, "frame_width": 320, "frame_height": 180,
    "quality_limitation_reason": "bandwidth",
    "quality_limitation_durations": {"bandwidth": 9.1, "cpu": 0, "none": 0.9, "other": 0}
  }]
}
```

| Field | Live source |
| --- | --- |
| `encodings` | `RTCRtpSender.getParameters().encodings`, lowest rung first |
| `sdp_rids` | Send RIDs in the negotiated `a=simulcast` and `a=rid` lines |
| `sdp_video_codecs` | Distinct lowercase negotiated video codecs, excluding RTX, RED and FEC |
| `sfu_rids` | RIDs registered on the SFU's producer or track |
| `layers` | Video `outbound-rtp` stats per RID, with the codec MIME type in lowercase |

All sources must agree on three active RIDs. Every RID must transmit on Clean
and in receiver mode, with heights ascending to 720. On an impaired sender
uplink, top rungs may stay at zero frames and bytes if every rung below the
lowest dormant one transmits and a transmitting rung spent time limited by
`bandwidth`. A dormant layer may omit `codec`, `encoder` and frame dimensions.

Relay rows report a `ladder` object from the live catalog and session stats.
`catalog_renditions` lists three H.264 renditions (`name`, `codec`, `width`,
`height`) ascending to 1280×720. `active_renditions` lists those that
transmitted (`name`, `frames_sent`, `bytes_sent`). Clean requires the 720p
rendition and impaired runs require at least one.

Use `up` for sender mode and `down` for receiver mode. Count encoded H.264
and Opus payload bytes offered to that leg before network loss, across all
transmitted layers. Reject missing counters. The shaper must exit successfully
and observe traffic both ways, with at least half the encoded bytes in the
media direction. Reverse traffic cannot make up the difference.

## Profiles and publication

[Epoch 1](../profiles/epoch-1/) snapshots MoQ's built-in cellular and
near-zero profiles and its audio-quality A/V profiles from
[the original profile revision](https://github.com/moq-dev/moq/tree/d3aa92f629852ccf31f52c1adbe9233c827f9b61).
The runner swaps whole links when the original bottleneck points the other
way. LiveTok-parity applies the cap and loss on the media path with equal
propagation delays each way and the shaper's default 1500-byte burst and
100 ms queue. The bandwidth drop starts at 10 s into the scored window, like cellular-step, and
recovers at 30 s. Every output includes the exact seeded TOML.

Every scenario starts with a 30-second warmup (`warmup_s` in the
[policy](../profiles/epoch-1/policy.toml)), then scores `duration_s` seconds.
Congestion control and layer selection ramp up under the same impairment but
outside the scores, and `startup` metrics report how long that took. The value
covers stock Chromium P2P, which needs 24.25 s to reach 720p. Adapters receive
one continuous clip and no hint of the boundary.

Profile steps count from the end of the warmup and always follow a 10-second
scored baseline. The runner adds the warmup to each `at` in the seeded TOML
because the shaper counts from its own start. The upstream `av-bloat` and
`av-staircase` profiles had a 30-second lead-in. It is now the shared warmup
plus the 10-second baseline.

Stationary scenarios score one 10-second clip. Dynamic scenarios include a
full clip after recovery, with 65 scored seconds for the upstream A/V staircase.
The shared stamper loops before assigning IDs and generating the audio pilot.
Epoch 1 has never been published, so these profiles changed in place with a
schema bump. After the first publication, change profiles or policy only in
a new epoch.

Each `<adapter>/<group>/<scenario>/<mode>/<seed>/` contains raw shaper and
adapter reports, resource samples, grader report, timeline and comparison
MP4. The final index pairs quality, coverage and interruption metrics. Each
summary spans seeds 1, 2 and 3 with median, inclusive IQR, minimum and
maximum. A missing measurement in any seed yields a null summary. The runner
checks the matrix and hashes of its verified evidence before atomically
renaming the staged directory.

## Calibration and host evidence

Reproduce the codec reference with
`quest gate nix develop --command python3 -m runner.calibrate`. The ten-second
stamped clip at 720p30 scored about 85, 91 and 94 mean VMAF at 1.5, 2.5 and
4 Mbps with x264 veryfast zerolatency, each with 100% frame coverage and
zero freezes. Mono libopus at 32, 48 and 64 kbps
scored about 3.21, 3.59 and 3.72 ViSQOL MOS, each with 100% audio coverage,
zero silence and no underruns. This calibration is separate from the contender
matrix.

The runner logs cumulative host CPU and idle seconds, used memory and
per-process CPU seconds and RSS for its process tree to `host.jsonl`.
Take differences between monotonic samples for utilization. Sampling starts
when the runner sends the bound shaper address to the adapter, repeats
every second and ends at adapter exit.

The epoch-1 Clean gates apply to the scored window of every seed. Require
native 1280×720 decoding in every frame, at least 29 effective fps and 98%
frame coverage. All startup metrics must exist, with 720p reached within the
warmup. Mean VMAF must reach 70 and ViSQOL
MOS 2.8. These are sanity floors with room for software encoders
and VoIP Opus. Require at least 98% audio coverage and at most
2% silence so a short surviving fragment cannot pass. Median signed lip
offset must be within ±30 ms with at least 80% of pairs within ±45 ms,
allowing initial convergence while checking drift. Two consecutive full
one-second intervals below 5% host idle invalidate a capture. I/O wait and
steal count as busy. Offline stamping and grading are outside that window.

## Voice AI epoch-1 harness

Voice adapters use the audio-only contract exposed by `python3 -m runner.voice`.
The runner passes `--scenario`, `--max-latency-ms`, `--input-dir`, `--output-dir`,
`--impairment-endpoint`, `--manifest-out`, `--events-out`, `--uplink-asset`,
and `--downlink-asset` to each adapter. The asset flags carry the epoch policy's
pinned IDs and each role's metadata must echo them.
`ws-opus` negotiates Opus at 48 kHz mono. The explicit `ws-pcm16` row negotiates
raw 24 kHz mono PCM16 binary frames. JSON manifests must contain live negotiated
values, encoded byte counters for both directions, component pins, and the selected
media hop. Command-line declarations are never accepted as runtime evidence.

Each executable runs twice, with `--adapter` naming the row and `--role` set
to `agent` or `caller`. Use `--control-dir` for out-of-band signaling and
`--bind-ip` for the local media socket. The agent binds the requested
`--impairment-endpoint` at port zero, prints one flushed JSON line such as
`{"ready":"10.231.0.2:41234"}` with its assigned address, then serves media.
All transports bind the agent veth. The caller connects to the endpoint supplied
by the runner, and every media packet crosses the dedicated veth path.
Both processes exit zero after media drain.

Write separate observations to each role's `--manifest-out` and `--events-out`.
Both report adapter, transport, negotiated codec (`opus` or `pcm16`), sample
rate, channels, and versions. The agent reports its bound `local` socket,
`encoded_bytes.down`, and the ordered `peer_history` for every NAT-rebind flow.
The caller reports `encoded_bytes.up`, selected hop, interface, and playout
settings. Uplink profiles must emit a monotonic `utterance_started` or
`speech_started` event. NAT-rebind callers bind the initial caller veth address
and reconnect after the supervisor rotates it. Place
`agent.metadata.json` and `caller.metadata.json` in the output
directory alongside the grader's uplink and downlink captures. The epoch policy
pins `uplink_asset_id = "caller-turn-01"` and `downlink_asset_id =
"downlink-reply-01"`, and both role metadata files must report those IDs. Shared
metadata fields must agree. The runner merges the observations before grading.

Voice cells emit `impairment.report.json`. Every transport uses the unprivileged
two-network-namespace Linux `veth` and `tc netem` harness, with the same
directional packet accounting, queueing, bursts, slots, and event-anchored phase
transitions. The backend enforces a directional 50% byte floor against encoded
media. The orchestrator samples the dedicated media veth counters to
`wire_bytes_series.jsonl` at 10 ms monotonic intervals. A complete publication
contains three deterministic seeds for every adapter/profile cell, Clean sanity
passes, raw impairment and adapter reports, transcript and timeline JSONL, and
playable conversation evidence. Any missing cell or changed evidence aborts the
atomic publication.

For downlink TTS profiles, the agent must write a monotonic `first_audio` event
when the first reply audio is observed. The loss phase is applied on the agent
veth from that event so the TTS transition is anchored to observed audio timing
instead of process launch.
Anchor events (`utterance_started`, `speech_started`, `first_audio`) carry
`monotonic_ms` read from the host's `CLOCK_MONOTONIC`, written once the event has
happened. The runner voids a capture whose stamp falls outside it, so convert
browser `performance.now()` readings before writing them.

Every adapter runs a scenario at the same `max_latency` budget. Blackout placements
run at the 750 ms default, and their `-tuned` twins repeat the identical impairment
at 1500 ms. The `pareto-*` scenarios sweep the full 150 to 3000 ms grid mid-utterance.

Publish to `runs/voice-epoch-1/<run-id>/`, apart from the A/V runs:

```sh
quest gate nix develop --command python3 -m runner.voice runs/voice-epoch-1/new-run
```

netem counts queue entries, and segmentation offload would let one entry carry a
whole TCP or QUIC batch. `gso_max_segs 1` stops TCP batches at the sender, and a
`tbf` parent on both veth ends splits `UDP_SEGMENT` batches, so no entry exceeds
one 1514-byte Ethernet frame and TCP sees a blackout as wire loss. Voice runs also use the
`tc netem seed` option, so the runner fails before capture unless the Linux
kernel and iproute2 are both version 6.7 or newer.
