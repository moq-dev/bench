# A/V runner

Run from the repository root on a dedicated Linux benchmark host. The full
command runs every row in [the registry](matrix.py). The host must allow unprivileged user
namespaces. The runner checks for iproute2 6.7 or newer, the first
with a seeded `tc netem`, and for Linux 6.13 or newer, the first whose `tbf`
counts a batched UDP send in its backlog.

```sh
quest gate nix develop --command python3 -m runner runs/1/new-run
quest gate nix develop --command python3 -m runner .tmp/smoke --adapter webrtc-chrome-p2p --scenario low-bw
```

## Reproduce in one command

The external setup path does not require `quest`. On Linux, check prerequisites
and run a small diagnostic capture directly inside `nix develop`.

```sh
nix develop --command just doctor
nix develop --command just smoke
```

Prefetch all pinned media, model and perceptual inputs for offline media and grading with
`nix develop --command just prefetch`.

The capture recipes use `runs/1/new-run`, `runs/voice-epoch-3/new-run`, and
`.tmp/smoke` by default. Set `BENCH_OUTPUT=/path/to/run` to choose another
destination. A repeated smoke run resumes verified seeds. Remove its output
directory when you want a fresh diagnostic capture.

A full run needs a new destination. It holds an exclusive host lock through
grading and publishes the whole matrix by rename only after every seed passes.
Start a failed full run again in a new directory.

## Diagnostics

Both runners accept `--adapter`, repeatable `--seed 1|2|3`, `--keep-failed` and
`--resume`. Select a Voice scenario with `--profile`. For A/V, combine
`--suite bufferbloat|livetok-parity|workloads`, `--scenario` and
`--mode sender|receiver`. An empty intersection is an error. The runner checks
Clean first for the selected rows and seeds. A relay or SFU uses its shared
sender Clean baseline even for a receiver run. Omitting `--seed` selects all three.

```sh
quest gate nix develop --command python3 -m runner .tmp/av --suite livetok-parity --adapter moq-js-direct --mode receiver --seed 2
quest gate nix develop --command python3 -m runner.voice .tmp/call --adapter webrtc-chrome-tuned --profile nat-rebind --seed 1 --keep-failed
quest gate nix develop --command python3 -m runner.voice .tmp/call --adapter webrtc-chrome-tuned --profile nat-rebind --seed 1 --resume
```

### Fast MoQ inner loop

Use the diagnostic quick runner when iterating on a local MoQ checkout. It
uses seed 1 and runs `moq-native-direct` for `clean`, `cellular-step`, and
`av-bloat`, plus `moq-js-direct` for `clean`, `blackout-1500-mid`,
`tts-blackout-2000`, and `nat-rebind`.

```sh
nix develop --override-input moq path:../moq --command just quick
nix develop --override-input moq path:../moq --command just quick --suite av --baseline
python3 -m runner.quick .tmp/quick --resume --compare .tmp/quick-pinned
```

The command is diagnostic only. It never writes `index.json`, still enforces
the shared netem and Clean gates, and prints quality metrics paired with
coverage, freezes or silence, latency, and recovery. A local flake revision is
accepted for these diagnostic captures and recorded in each runtime manifest.
Full matrix runs and publication checks continue to require the exact
`flake.lock` MoQ revision.

Any filter, A/V latency override, `--keep-failed` or `--resume` makes the run
diagnostic. It never writes `index.json`. Diagnostics grade one seed at a time
and save each accepted directory immediately. Add `--resume` to reuse it after
a later failure. The runner compares the evidence hashes in `.verified.json`
and rechecks the active MoQ source identity, profile, transport, impairment and grades. It measures changed
seeds again and refuses destinations containing `index.json`. Move notes and
extra files outside a seed directory before resuming. The runner refuses to
replace a seed containing unexpected entries. Use a fresh destination to
compare different builds.

With `--keep-failed`, inspect `<output>.failed/work/` for raw captures,
timestamps and manifests, and `work/evidence/` for the profile, host log and
supervisor and adapter stderr. If validation fails after grading, the completed
grades remain under `graded/`. A grader that fails midway can leave no output.
A subsequent failure gets its own suffix. These directories may contain large
raw media files.

## Batches

Both suites [capture a batch](batch.py) before starting any graders. Each
batch uses at most one worker per physical core and budgets 2 GB of available
memory per worker. No grader competes with a live capture.

- **A/V.** Each worker grades one capture with one thread each for VMAF and
  x264. Matched frames go straight to FFmpeg through pipes. Allow 4 GB per
  capture for raw media (2.9 GB at 70 s), temporary audio and evidence.
  Eight workers need 32 GB free beyond the stamped inputs and past results.
- **Voice.** Each batch holds up to 64 captures, allowing 10 MB each for
  audio, logs, scratch and evidence. Workers split the batch evenly. Each
  loads Parakeet once and starts a fresh stream per call.
- **Failures.** All Clean captures are graded and gated before the first impaired
  one starts, and never share a batch with one. A failed capture still ends the run at
  once, except a `ContendedHost` void, which a full run may rerun twice after the
  remaining captures in its phase finish. A failed grade ends it after the rest of
  its batch was captured. Either way nothing is published.
- **Between captures.** Every grader process is gone and every file is written back
  before a capture starts, so it competes with nothing from the one before it.
- **Interrupts.** The kernel kills every grader with the runner. A run stopped by
  anything but Ctrl-C leaves its staging directory, named `tmp*`, beside the output.
  The workflow's machine is wiped after each job. After a manual run, remove it yourself.

## Adapter contract

Install an executable at `adapters/<row>/run`. The runner starts it twice per
seed, once per role, in two network namespaces joined by a single `veth`. Each
namespace has its own loopback and no other route, so every packet between the
roles crosses the impaired link. All file paths are absolute.

| Argument | Contract |
| --- | --- |
| `--role impaired\|peer` | The end of the link this process holds. `impaired` is the client. `peer` hosts the other peer, or the SFU or relay plus its unimpaired peer |
| `--mode sender\|receiver` | Whether the impaired role sends or receives media |
| `--local-ip`, `--peer-ip` | `10.231.0.1` and `10.231.0.2` for `impaired`, swapped for `peer` |
| `--control-dir` | Empty directory shared by both roles for signaling files, Unix sockets and `origin.json` |
| `--input-video`, `--input-audio` | Sending role only. Read-only stamped Y4M and WAV. Play both in real time from a shared monotonic origin |
| `--output-video`, `--output-audio`, `--timestamps-out` | Receiving role only. Presentations, including gaps and repeats, per the [grader contract](../grader/README.md), timed as [below](#presentation) |
| `--min-latency-ms`, `--max-latency-ms` | Optional decoupled playout floor and skip ceiling in ms (set on `workloads/*` scenarios or diagnostic overrides). Adapters apply only bounds their own stack can enforce and report `latency_budget` with `null` for unsupported bounds |
| `--manifest-out` | Write this role's JSON observations below |

1. Signal through `--control-dir`, never across the link unless the protocol
   itself requires it. Publish files with an atomic rename. Reach the SFU or
   relay at `10.231.0.2` across the veth and at `127.0.0.1` locally. A relay
   can bind both by listening on all addresses in the peer namespace.
2. The impaired role connects in both modes. Stock ICE gathers and selects
   the two `veth` addresses. Never rewrite candidates.
3. As frame 0 starts playing, the sending role writes
   `{"origin_ms": <CLOCK_MONOTONIC in ms>}` to `origin.json`. This must
   happen within 40 seconds of launch. The receiving role copies that number
   into `timestamps.json` and logs every capture time on the same clock.
   Browsers must convert their `performance` clock first.
4. Drain the capture and exit zero within 20 seconds of the other role.

Neither role learns the warmup, scenario or profile. Disable fallback paths and reject
renegotiations that leave this contract.

If an adapter of either suite compiles or bundles anything, put that in an executable
`build` beside `run`. The runner calls it once before the first capture, with network
access. A build during a capture would take its cores.

The bottleneck always follows the media, so the mode picks which side of a relay
or SFU it is on. A direct row has no such side: with the same program at both
ends, receiver mode only swaps which end connects. `Row.modes` therefore gives
those rows sender mode alone. MoQ JS Direct runs both everywhere because its ends
differ, and the relays and SFUs run Clean once.

Each role reports what it observed in session metrics or selected ICE stats.
When a peer hosts a relay or SFU, it reports the live relay, LiveKit server or
mediasoup worker process ID in the capture namespace as `server_pid`.
The runner merges both into `adapter.json`, rejecting any disagreement, and
keeps the peer's own report under `peer`. The merged shape for a browser P2P
run follows. All values, including the remote socket, must reflect the actual
run. Copying command arguments into a manifest cannot establish the selected
path.

```json
{
  "adapter": "webrtc-chrome-p2p", "mode": "sender",
  "topology": "p2p", "transport": "webrtc-udp",
  "video_codec": "h264", "audio_codec": "opus",
  "encoder": "OpenH264", "decoder": "FFmpeg",
  "h264_profile": "42e01f", "audio_bitrate_bps": 32000, "opus_mode": null,
  "quality_limitation_reason": "none",
  "quality_limitation_durations": {"bandwidth": 0, "cpu": 0, "none": 60, "other": 0},
  "cpu_limited_pct": 0,
  "ice_pair": {"local": "10.231.0.1:43127", "remote": "10.231.0.2:48430"},
  "versions": {"chromium": "145.0.7632.6"},
  "encoded_bytes": {"up": 1593224},
  "receiver": {"presentation": {
    "refresh_ms": 16.6, "playing_refresh_ms": 16.7, "display_feedback_ms": -0.2, "scanout_ms": 16.6, "audio_output_ms": 30,
    "decoded_frames": 1200, "presented_frames": 1180, "estimated_frames": 20
  }}
}
```

Video encoding and decoding must run on the CPU. The runner rejects known
hardware backends by name where the stack reports one. MoQ JS reports only
`WebCodecs VideoEncoder` and `WebCodecs VideoDecoder`. Those API names do
not identify the backend, so the browser ends rely on Chromium's
`--disable-gpu` flag.

`h264_profile` is the six lowercase hex digits of the active H.264
profile-level-id from WebRTC stats or the MoQ player's AVC codec string.
On MoQ relay rows it describes the last played rendition. Its level can
change when the player switches rungs.
`audio_bitrate_bps` records the final encoder target. In both A/V and Voice,
`opus_mode` is the encoder application (`voip` or `audio`), null for PCM or
when the stack exposes no application readback. Pion and WebSocket Opus
read it with `OPUS_GET_APPLICATION` at each end.

The hop comes from the impaired role. Both P2P roles report their `ice_pair`,
and the two must mirror each other. MoQ uses `hop` in place of `ice_pair`.
Only WebTransport may omit `hop.local` because the browser API does not
expose the local socket.
Supply exact component versions or full git revisions for the registry's
components. Both MoQ components must match the flake lock. Versions must
remain constant across all seeds and scenarios for a row. Additional
diagnostics are preserved. The runner can check consistency with independent
kernel counters and grader measurements. Adapter reviews must still verify
the origin of runtime observations.

WebRTC senders report the final quality limitation reason and cumulative
durations in seconds from outbound video RTP stats. P2P reports them at the
top level and SFUs report them for each simulcast layer. For each transmitting
layer, divide CPU seconds by the sum of all four durations (zero share if
all are zero). The highest share as a percentage is `cpu_limited_pct` in
`adapter.json` and the corresponding seed in `run.json`. The runner checks
the calculation and voids Clean on any CPU time and impaired captures above
2%. Every browser A/V row drains for ten seconds plus its requested playout
floor, including on Clean, so queued media can finish playing.

Chromium WebRTC adapters must include the native `decoded_sizes` histogram
returned by [the track writer](../adapters/chromium/), for example
`{"640x360": 30, "1280x720": 270}`. Counts must cover every captured frame.
They must match the per-frame sizes in `timestamps.json` for each resolution,
warmup included. The runner applies the same check to any adapter that
reports the histogram.

### Presentation

Every graded time is when media reaches the user's screen and speaker. `presentation`
in [the registry](matrix.py) says who adds the last delay, per mode where the receiving
end differs. A row cannot omit it.

| Value | `timestamps.json` from the adapter | The runner |
| --- | --- | --- |
| `runner` | When the player hands each picture and each buffer to its output. Never add a display or speaker delay | Adds the reference device's delay |
| `browser` | Chromium's own schedule for reaching the user, with the delays in `receiver.presentation` | Changes nothing, and refuses a browser on any other device |

The reference device is `[presentation]` in the [policy](../profiles/epoch-1/policy.toml),
what headless Chromium and its fake speaker report. [`presentation.py`](presentation.py)
applies it:

- **Display.** A picture waits for the next 60 Hz refresh, then takes one refresh to scan
  out. Pictures that share a refresh stay in order, a microsecond apart, as in the
  [Chromium capture](../adapters/chromium/). 30 fps meets the refresh at the same point for
  a whole run, so seeds 1, 2 and 3 start it 0, 1/3 and 2/3 of a refresh after the origin.
- **Speaker.** Every buffer sounds 30 ms after its hand-off.

The runner validates the adapter's own times first. `presentation.json` records them for
native rows with the delays applied, or the delays the browser reported. Epoch 1 changes
the device only with a schema bump, and never for one row.

A browser player that cannot use the [shared capture](../adapters/chromium/) must still time
both tracks at the user and report the same `receiver.presentation` fields.
For MoQ browser receivers, the canvas provides no compositor feedback, so
`display_feedback_ms` is null and every painted video needs a full measured
refresh of scanout. The speaker tap includes the device delay. Its
`speaker_withdrawn_ms` must be zero, just as for Voice.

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

An impaired sender uplink may leave top rungs dormant, but only if a transmitting rung spent
time limited by `bandwidth`. A dormant layer may omit `codec`, `encoder` and frame dimensions.

Relay rows report a `ladder` object from the live catalog and session stats.
`catalog_renditions` lists three H.264 renditions (`name`, `codec`, `width`,
`height`). `active_renditions` lists those that
transmitted (`name`, `frames_sent`, `bytes_sent`).
In sender mode, the relay peer also requests the two lower rungs over loopback.
Both exporters must stay alive through the clip. On Clean all three rungs
must transmit, and the lower two must keep advancing in the publisher's
one-second reports during playback, including warmup. The first report must
show frames on both lower rungs. The native peer signals the report reader
when both exporters deliver media or the first media second ends, whichever
comes first. The publisher keeps its own clock and reports final totals at EOF.
An impaired upload must transmit at least the lowest rung and can leave only
consecutive top rungs dormant. In receiver mode the player alone selects
renditions and Clean requires 720p.

Use `up` for sender mode and `down` for receiver mode. Count encoded H.264
and Opus payload bytes offered to that leg before network loss, across all
transmitted layers. Reject missing counters.

### Link samples

Each A/V seed records `wire_series.jsonl` every 100 ms, including warmup. Each row
has the actual `time_ms` relative to frame zero. Both `up` and `down` give the outer
queue's cumulative transmitted `bytes`, its current `backlog` in bytes and the
outer queue's cumulative `drops` counter. The chart divides transmitted bits by elapsed
time. The scored bitrate also accounts for the change in queued bytes. Both
use the same kernel readings at the start and end of scoring.

### Bitrate demand

Each stack keeps the bitrates it ships, whether its library's default or its
project's published setup: the highest and starting video bitrates, the lower
rungs and Opus. Below that, the stack's congestion control decides.

| Row | Highest 720p | Start | Lower rungs | Opus | Set by |
| --- | ---: | ---: | --- | ---: | --- |
| Chrome P2P | 2.5 Mbps | 300 kbps | | 32 kbps | [libwebrtc](https://webrtc.googlesource.com/src/+/refs/heads/main/video/config/encoder_stream_factory.cc) |
| LiveKit | 1.7 Mbps | up to 1 Mbps | 450 and 160 kbps | 48 kbps | LiveKit's SDK presets |
| mediasoup | 5 Mbps | 1 Mbps | 1 Mbps and 500 kbps | 32 kbps | [mediasoup's demo](https://github.com/versatica/mediasoup-demo/blob/v3/app/src/RoomClient.js) (`videoGoogleStartBitrate: 1000`, `initialAvailableOutgoingBitrate: 1 Mbps`). Opus is libwebrtc's |
| MoQ native | 4 Mbps | 4 Mbps | relay: 1.4 Mbps and 400 kbps | `audio_bitrate_bps` | `moq`, which codes the mono clip as stereo |
| MoQ JS | 4 Mbps | 4 Mbps | relay: 1.4 Mbps and 390 kbps | 32 kbps | `@moq/publish` |
| MoQ JS Direct | 4 Mbps | 4 Mbps | | 32 kbps from the browser, see `audio_bitrate_bps` from the server | The sending end: `@moq/publish` or `moq` |

On a fast link, part of a row's picture and audio quality is therefore the
bitrate its stack ships, not its transport. Read them beside the kernel's byte
counts in `impairment.report.json`, which the site shows as
`link.bitrate_bps` (delivered) and `link.offered_bitrate_bps` (offered).
Each stack's `encoded_bytes` [counts different things](../publish/README.md#bitrate).

## Impairment

[`netns.py`](netns.py) builds the namespaces and one egress queue per
direction, `up` on the impaired end and `down` on the peer's. Each queue is
a stack of up to three kernel stages.

| Stage | Applies |
| --- | --- |
| `tbf` at line rate | Splits UDP GSO buffers, so each datagram gets its own loss draw |
| `netem` | `loss`, `delay` and gaussian `jitter` drawn from the cell's `seed`. A line-rate `rate` keeps jitter from reordering |
| `tbf`, or `netem` with a `batch` | `rate`. The queue holds the bytes that take `queue` to send at the current rate |

Rates count whole Ethernet frames. `batch` releases at most `count` datagrams
per `window`, which also caps the packet rate. Only `netem` can release grants
behind a rate, and it bounds the queue by 1200-byte packets. The runner refuses
a profile field it cannot apply.

Voice puts a whole profile in one `netem` behind the first stage, which also
bounds its queue by 1200-byte packets. [`fixtures/tc.json`](fixtures/tc.json)
locks the `tc` commands of every current profile in both suites.

Steps change the last stage in place, so nothing queued is dropped. `tbf`
drains the backlog at the new rate. `netem` keeps the departure times of
packets it already scheduled. Each step lands at `origin_ms + warmup_s + at`.
Both runners keep one `tc` open per link end. A/V reads interface counters
through persistent `ip -batch` processes and Voice reuses its caller's `ip`
process to rotate the address. No live step waits for a new process to get a CPU.
Changes due together share the preceding traffic window and run in one wakeup.

`impairment.report.json` holds raw `ip -s link` and `tc -s qdisc` snapshots
from the start, every step and the end, plus bytes per direction and scheduled
and applied step times.

For Lossy Wi-Fi and 3G the rate-limited media path uses the cell seed.
The reverse path uses `seed ^ 0x5A17` so feedback has a distinct loss
sequence in both sender and receiver modes. The runner verifies both
seeds against the kernel readback.

In A/V schema 13 and later, `scored` holds raw `tc` queue and egress filter counters as the warmup ends
and as the clip ends. Each veth has a `clsact` match-all pass action that counts
bytes before drops. Its growth in the media direction is `verdict.offered_bytes`.
The filter reads bracket the queue reads in the same two batches.
The unlocked `tc_fill_qdisc` can read transmitted bytes and backlog on
opposite sides of a dequeue, so an apparent `offered_bytes` shortfall of up to one wire
frame (`netns.FRAME`, 1,514 bytes) is accepted. Raw counters remain unchanged,
and a larger shortfall voids the seed. The post-drop count
`verdict.scored_bytes` is the growth in the outermost queue's `bytes` plus
`backlog`. This excludes the warmup backlog and includes the backlog at
the end of the clip, regardless of how long the stack takes to exit. What a stack holds back in its own buffers counts once it sends it, at
both ends alike. Dividing by `scored_ms`, the time between the two readings,
keeps a few ms of lateness out of the rate. Both readings use the open `tc`
process and change nothing on the link.

The runner requires:

- traffic both ways, with at least half the encoded bytes sent in the media
  direction. Reverse traffic cannot make up the difference.
- the cell's profile name, and its seed as the kernel reports it.
- every step in order, less than one second late, with media flowing before
  and after it.
- both `scored` readings, less than one second late too, with media in between.
- media endpoints on `10.231.0.1` and `10.231.0.2`, and one `origin_ms`
  across both roles.

## Profiles and publication

[Epoch 1](../profiles/epoch-1/scenarios.toml) snapshots MoQ's built-in cellular and
near-zero profiles and its `av-bloat` profile from
[the original profile revision](https://github.com/moq-dev/moq/tree/d3aa92f629852ccf31f52c1adbe9233c827f9b61).
The runner swaps whole links when the original bottleneck points the other
way. Wireless loss on Lossy Wi-Fi and 3G and Gaussian jitter on Cellular
step, Cellular deep and Screen share apply both ways, including ACKs and
RTCP. Only the media path carries the cap. LiveTok-parity uses equal
propagation delays each way and moq-shaper's default 1500-byte burst and
100 ms queue. The bandwidth drop starts at 10 s into the scored window, like cellular-step, and
recovers at 30 s. Every output includes the exact seeded TOML.

Within an epoch under development, declare a scenario under `[scenarios.<name>]`
in [scenarios.toml](../profiles/epoch-1/scenarios.toml) with its group and link
settings. Add its duration and any preset in [policy.toml](../profiles/epoch-1/policy.toml).
Keep the public label and description in [catalog.json](../publish/catalog.json)
under `<group>/<name>`. The runner visits groups and scenarios in declaration
order, with Clean first.

Every scenario starts with a 30-second warmup (`warmup_s` in the
[policy](../profiles/epoch-1/policy.toml)), then scores `duration_s` seconds.
Congestion control and layer selection ramp up under the same impairment but
outside the scores, and `startup` metrics report how long that took. The value
covers stock Chromium P2P, which needs 24.25 s to reach 720p. Adapters receive
one continuous clip and no hint of the boundary.

Profile steps count from the end of the warmup and always follow a 10-second
scored baseline. The upstream `av-bloat` had a 30-second lead-in, which is now the
shared warmup plus that baseline.

Every scenario must add something no other one tests. Neither suite
tests burst grants (`cellular-bursty`). Voice also omits the other cellular
profiles because their caps leave the Opus rows uncongested. A/V omits
`av-staircase`, which drops twice over the range `av-bloat` crosses at once.

Stationary scenarios score one 10-second clip. Dynamic scenarios include a
full clip after recovery.
The shared stamper loops before assigning IDs and generating the audio pilot.
Epoch 1 has never been published, so these profiles changed in place with a
schema bump. After the first publication, change profiles or policy only in
a new epoch.

Each `<adapter>/<group>/<scenario>/<mode>/<seed>/` contains raw impairment,
adapter and presentation reports, resource samples, grader report, timeline and comparison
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

The runner logs cumulative host CPU, idle and steal seconds, used memory and
per-process CPU seconds, run-queue wait (`wait_s`) and RSS for its process tree
to `host.jsonl`. Each entry carries host `pid` and `ppid` and capture-namespace
`ns_pid` (null outside the capture). The supervisor records both endpoint
PIDs in the shared capture namespace under `pids` in the A/V impairment report
or Voice `backend.json`. Take differences between monotonic samples for utilization.
Sampling starts as the runner creates the namespaces, repeats every second and
ends once both roles exit. A/V and Voice share this monitor,
[`host.py`](host.py).

Two rules void a capture on a contended host, from launch to exit:

- **Idle.** Two consecutive full one-second intervals below 5% host idle. I/O
  wait and steal count as busy.
- **Wait.** Any adapter thread spent more than 20 ms of any 100 ms ready to run
  without getting a core. That is one Opus packet, the media period every row
  shares. `max_wait` in each sample holds the longest wait since the last one
  that counts against the host.

Waits come from each thread's `schedstat`, read every 10 ms along with whether
the thread sleeps. Linux 6.12 and later can book a sleep as a wait
([proposed fix](https://ratatoskr.run/lkml/2026/09/17538628)). A sleeping thread
waits for no core, so only the part of a wait after the thread was last seen
asleep counts, in `max_wait` and `wait_s` alike. Each scan also looks for new
threads, and a new one counts as asleep up to the last scan that did not find
it. Any other thread never seen asleep has its whole wait counted.

An adapter that starves itself keeps its result. The wait rule ignores:

- a thread that narrowed its own CPU affinity or lowered its own priority.
- a wait during which the adapter used over 95% of the host by itself.
- the part of a wait that is longer than other processes ran meanwhile, unless
  the runner itself was denied some cores. Their CPU comes from the clock of every
  process outside the adapter and the runner, whoever owns it. Each scan starts by
  reading them, and reads them again if that leaves a wait unexplained. The CPU of
  one that exited in between comes from its parent, once that has waited for it.

Steal is not other work here. A guest cannot tell a core that was taken away from
an idle one whose sleep the hypervisor booked as a wait. It still counts as busy
for the idle rule, and `max_wait` shows it as `steal_ms` beside each single wait
(`waits_ms`), the thread's name and the CPU of the adapter, other processes and
the whole host meanwhile.

One case stays ambiguous. When an adapter's own threads queue behind each other
while other work also runs, the wait counts as contention. The full runner
allows at most two capture reruns for these voids across the whole run. It
discards each voided capture and records its cell, seed, reason and UTC time in
`index.json` and the published run provenance. A third contention void aborts
the run. Before a retry, the runner waits for the host to meet the policy's idle
level for three consecutive samples. Diagnostic captures never retry.

The Clean gates, `[clean]` in the [policy](../profiles/epoch-1/policy.toml), enforce objective
capture integrity only, on the scored window of every seed. They also require native 1280×720 in
every frame, 720p reached within the warmup, and silence within `max_silence_pct`. Subjective metrics (latency, cadence, lip-sync
offset) are reported neutrally rather than gated on Clean. Offline stamping and
grading are outside the monitored window, and never overlap it.

## Voice AI harness

Voice adapters use the audio-only contract exposed by `python3 -m runner.voice`.
The runner passes the flags in [`network.py`](voice/network.py) to each adapter. The asset flags
carry the epoch policy's pinned IDs and each role's metadata must echo them.
`ws-opus` negotiates Opus at 48 kHz mono. The explicit `ws-pcm16` row negotiates
raw 24 kHz mono PCM16 binary frames. JSON manifests must contain live negotiated
values, encoded byte counters for both directions, component pins, and the selected
media hop. Command-line declarations are never accepted as runtime evidence.

Each executable runs twice, with `--adapter` naming the row and `--role` set
to `agent` or `caller`. Use `--control-dir` for harness coordination, including port discovery and
turn events. WebRTC offers, answers and reconnects cross the impaired veth. Use
`--bind-ip` for the local media socket. The agent binds the requested
`--impairment-endpoint` at port zero, prints one flushed JSON line such as
`{"ready":"10.231.0.2:41234"}` with its assigned address, then serves media.
All transports bind the agent veth. The caller connects to the endpoint supplied
by the runner, and every media packet crosses the dedicated veth path.
Both processes exit zero after media drain.

The runner passes `--call-mode normal` for every ordinary call, including
blackouts and address changes. Use `--call-mode cold-connect` to speak while
dialing and `--call-mode aec` for overlapping speech in the echo room. Only
`aec` receives `--aec-params`, a JSON object with `rir_asset_id`,
`acoustic_delay_ms`, `far_lead_ms` and `enr_db`. Neither role receives a
scenario name or reads the policy or runner-private `work/evidence/profile.toml`.
The runner stamps `scenario` and `scenario_kind` into merged metadata.

Write separate observations to each role's `--manifest-out` and `--events-out`.
Both report adapter, transport, negotiated codec (`opus` or `pcm16`), sample
rate, channels, and versions. The agent reports its bound `local` socket,
`encoded_bytes.down`, and the ordered `peer_history` for every NAT-rebind flow.
An agent hosting a relay or SFU also reports its live `server_pid` in the capture namespace.
The caller reports `encoded_bytes.up`, selected hop, interface, and playout
settings. WebRTC-UDP roles also report a non-empty `signaling` list of
`{local, remote, monotonic_ms}` live-socket observations. P2P rows report it
from both roles, and NAT-rebind rows include an observation at or after the
supervisor's `rebound_ms`. Uplink profiles must emit a monotonic `utterance_started` or
`speech_started` event. NAT-rebind callers bind the initial caller veth address. The supervisor rotates
it during the call. Transports with connection migration rebind their live
session, while other transports reconnect from the new address. Place
`agent.metadata.json` and `caller.metadata.json` in the output
directory alongside the grader's uplink and downlink captures. Every Opus row
encodes mono speech at 32 kbit/s. The caller finishes its turn, recovering from any address
rotation, before the agent replies. In `aec`, the
caller interrupts the reply `far_lead_ms` after it starts playing and echoes the
profile's `rir_asset_id`, `acoustic_delay_ms`, `far_lead_ms` and `enr_db` in its
metadata. Shared metadata fields must agree. The runner merges the observations before grading.

Voice cells emit `impairment.report.json`. Every transport uses the unprivileged
two-network-namespace Linux `veth` and `tc netem` harness, with the same
directional packet accounting, queueing, bursts, slots, and event-anchored phase
transitions. The backend enforces a directional 50% byte floor against encoded
media. The orchestrator samples the dedicated media veth counters to
`wire_bytes_series.jsonl` at 10 ms monotonic intervals. A complete publication
contains three deterministic seeds for every adapter/profile cell, Clean sanity
passes, raw impairment, adapter and presentation reports, a transcript, and a playable clip and
timeline JSONL of both turns. Any missing cell or changed evidence aborts the
atomic publication.

Every agent speaks its reply on one synthesis schedule, `tts_speed` in the epoch
policy. 20 ms chunk `i` exists `i * 20 / tts_speed` ms after the first one. At
`tts_speed = 6`, the speed Kyutai reports for its streaming
[Pocket TTS](https://github.com/kyutai-labs/pocket-tts/blob/796abfa0037a4172e9334566b3cfbf6df8eec240/README.md)
on a laptop CPU, the 8.09 s reply takes 1.35 s. The schedule models only the
synthesizer. Past the hand-off, each transport sends by its own rules.

The agent stamps every chunk as it enters the adapter's send path, before any
transport backpressure, and reports the stamps as `tts_handoff_ms`. It writes a
monotonic `first_audio` event at the first one, on every row. The runner voids a
capture that hands over any chunk before it exists, misses a chunk, falls more
than 100 ms behind at the median chunk, or stalls for more than 500 ms.

All Voice blackouts drop every packet in both directions. The runner reads
both loss settings back from the kernel at each transition. The rate cap stays
on the direction under test. For `tts-blackout-*` loss starts 500 ms after `first_audio`.
By then 37% of the reply exists. The rows do not all face the same test:

- **WebSocket and MoQ Opus** send each chunk as it is synthesized, so their player can
  hold about 2.5 s of speech when the loss begins. Later speech waits for the link
  to return, and has to arrive before that runs out.
- **`ws-pcm16`** synthesizes 2.3 Mbit/s into a 1 Mbit/s downlink, so its player holds
  under 0.8 s. That is the cost of sending uncompressed audio.
- **WebRTC** feeds a live track, which takes audio only as fast as it plays. Its
  hand-offs may therefore follow real time, and its player holds no more than its
  jitter buffer. It loses what plays during the blackout. That is a real limit of
  the transport, so the scenario does not hide it.

A kernel counter in front of the agent's netem queue proves the loss hit the
reply, because it also counts what netem drops. The runner voids the cell unless
packets were dropped and the agent still sent at least half of the reply's encoded
bytes after the loss began, not counting packet headers. `impairment.report.json`
records this as `unsent_share`, beside the raw counters in `raw.blackout`.

`aec` runs only on the browser rows, `VoiceRow.aec` in
[the matrix](voice/matrix.py), because only they play into the simulated room. The
Chrome and LiveKit rows cancel its echo with libwebrtc's AEC3. MoQ JS cancels
nothing yet and is scored as the uncancelled baseline (`aec_mode: "browser-baseline"`).
A run that asks for `aec` on another row is refused, and a full run without `aec`
on a listed row cannot publish.

Each step records when it was due and when it applied, and the runner voids a cell with a step
a second or more late, as on the A/V side. A blackout's end is due from its start, so this also
bounds how long one lasts.

Anchor events (`utterance_started`, `speech_started`, `first_audio`) carry
`monotonic_ms` read from the host's `CLOCK_MONOTONIC`, written once the event has
happened. The runner voids a capture whose stamp falls outside it, so convert
browser `performance.now()` readings before writing them.

Every caller test runs at three `max_latency_ms` limits: 750 ms under its own name, and 150 ms and 3 s as
`<test>-max-150` and `<test>-max-3000`. [The matrix](voice/matrix.py) generates those two from
`swept_max_latency_ms`, so no test can miss one. Rows with `VoiceRow.budgeted` false have no limit
to set and skip them, because they would only repeat the same cell. The limit covers what the caller says, so
`tts-blackout-*` has no sweep, and neither does `aec`, which scores the canceller.
The runner refuses two scenarios with the same link and limit.

A manifest's `max_latency_ms` is the skip ceiling the live receiver applied, and `min_latency_ms` is
the playout floor it applied (`0` by default). Chromium's `jitterBufferTarget` is a
floor only, Pion has no queue cap, and TCP delivers every byte in order. All WebRTC and WebSocket
rows report `max_latency_ms: null`. Browser WebRTC rows also report `buffer_wait_ms`.

Voice schema 18 and later pairs `uplink.end_of_turn_ms` with `uplink.trailing_lost_ms`. The latter counts
unreceived active 10 ms steps after the last received speech, excluding pauses. The delay of the
last received speech is null when no speech arrived or the missing ending reaches 200 ms.

Voice schema 20 and later adds `uplink.speech_arrived_ms`, for the same 10 ms of speech. It is when the
stack handed that speech to the agent. `uplink.end_of_turn_ms` adds the time an agent
that listens no faster than people talk still needs for what is queued ahead of it. Speech that
arrives in one late burst scores low on the first and high on the second, so neither is quoted alone.

Publish to `runs/voice-epoch-3/<run-id>/`, apart from the A/V runs:

```sh
quest gate nix develop --command python3 -m runner.voice runs/voice-epoch-3/new-run
```

netem counts queue entries, and segmentation offload would let one entry carry a
whole TCP or QUIC batch. `gso_max_segs 1` stops TCP batches at the sender, and a
`tbf` parent on both veth ends splits `UDP_SEGMENT` batches, so no entry exceeds
one 1514-byte Ethernet frame and TCP sees a blackout as wire loss. Voice runs also use the
`tc netem seed` option, so the runner fails before capture on an iproute2
older than 6.7. It shares the A/V runner's kernel floor of 6.13.

### Opus mode

Every Opus row runs the speech setting its own stack offers, which is libopus's `voip`
application. The one exception is the MoQ JS reply, in `audio` mode:

| Row | Caller to agent | Agent to caller |
| --- | --- | --- |
| `webrtc-chrome-*`, `webrtc-livekit-sfu` | `voip`, libwebrtc's fixed choice for mono | same |
| `webrtc-pion-p2p`, `ws-opus` | `voip` | same |
| `moq-native-*` | `voip`, from `Kind::Voice` | same |
| `moq-js-*` | `voip`, from `kind: "voice"` | `audio`, because `@moq/browser`'s libav.js encoder [ignores `opus.application`](https://github.com/moq-dev/moq/issues/13582) |

`voip` filters out speech below about 100 Hz and `audio` keeps it, so a capture shows which one ran.
On this corpus at 32 kbps the mode alone is worth 0.04 ViSQOL MOS on a clean reply and
0.05 across the `tts-blackout-*` losses, in favor of `audio`. It moves neither WER nor entity accuracy.
The two MoQ speech settings also stop sending when a talker is silent. The grader's pilot fills this
corpus's pauses, so the recorded MoQ calls still sent every packet.
Read a gap that small between `moq-js-*` and another row's reply as the mode, not the transport.

### Voice timing

A reply counts from when the caller hears it, on the same 30 ms speaker as the
[A/V rows](#presentation). A turn counts from when the agent's application takes the
audio, with no device delay, because an agent feeds a recognizer and has no speaker.
[`voice/presentation.py`](voice/presentation.py) applies this to every cell after the
capture and before the grader. `VoiceRow.presentation` in [the matrix](voice/matrix.py)
identifies who adds the speaker's delay.

| Value | `downlink_timestamps.json` from the caller | The runner |
| --- | --- | --- |
| `runner` | When the player hands each buffer to its output | Adds 30 ms |
| `browser` | When Chromium says the buffer is heard, with `presentation: {"audio_output_ms": 30}` in the manifest | Changes nothing, and refuses a browser on any other device |

- `timestamps.json` from the agent holds hand-off times on every row, Chromium agents
  included. An agent manifest that reports a `presentation` voids the run. With no start buffer,
  a packet later than every one before it leaves a small gap. The 10 ms step across that gap
  counts as lost if the gap is [2 ms or more](../grader/README.md#output-and-formulas).
- An agent that queues speech behind what it is still playing also logs `received`: when its stack
  delivered each chunk, as `{"sample": <first 48 kHz sample>, "received_ms": <monotonic ms>}`. The
  grader reads `uplink.speech_arrived_ms` from it. Chunks are used in order, so one that overtakes
  another counts from the later of the two. Chromium hands audio over only as it plays, so
  `VoiceRow.browser_agent` rows log none and both numbers are equal. The runner refuses a
  capture that logs `received` on such a row, or leaves it out on another.
- Read `audio_output_ms` from a running `AudioContext`'s `outputLatency`. Chromium rounds
  it to 3 ms for a page with microphone permission and to 8 ms without, so grant it.
- Both captures are required, and every block must fall inside the run on `CLOCK_MONOTONIC`.
  A capture may start before `origin_ms`.
- In `aec` a caller may play into a room device instead and report
  `presentation: {"device": "room"}`. The microphone hears that device, so the runner moves
  nothing and the echo keeps its timing. That device's delay is its own, so every `aec`
  report has a null `ttfa_ms` and downlink `latency_ms`.
- `first_audio`, `tts_handoff_ms` and `burst_origin_ms` mark the synthesizer's hand-off,
  before any playout, so no device delay applies. `origin_ms` in
  `downlink_timestamps.json` must be the first hand-off too.

`presentation.json` records both planes, the caller's own hand-off times with the delay
applied, or what the browser reported. Its `active_ms` pair bounds the resource
window on the monotonic clock, from the first turn's origin through the last
audio sample in either direction.
