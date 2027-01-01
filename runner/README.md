# Benchmark runner

Run from the repository root on a dedicated Linux benchmark host. The runner
requires unprivileged user namespaces, iproute2 >= 6.7 (seeded `tc netem`),
and Linux kernel >= 6.13 (`tbf` accounting for batched UDP sends).

This document covers the shared runner machinery (host checks, diagnostics,
batches, netem impairment, host contention monitoring) and the A/V matrix in
[matrix.py](matrix.py). For Voice AI specifics, see
[voice/README.md](voice/README.md).

```sh
quest gate nix develop --command python3 -m runner runs/1/new-run
quest gate nix develop --command python3 -m runner .tmp/smoke --adapter webrtc-chrome-p2p --scenario low-bw
```

## Setup and quick recipes

The external setup path does not require `quest`. On Linux, check prerequisites
and run a small diagnostic capture inside `nix develop`:

```sh
nix develop --command just doctor
nix develop --command just smoke
```

Download and verify all pinned media, Voice corpus, perceptual model, and ASR
inputs ahead of offline media and grading work with
`nix develop --command just prefetch` (accepts `--suite av|voice|all` and
`--cache PATH`). Adapter build steps may still need their normal toolchain
inputs.

The `just` recipes default to `runs/1/new-run` (`just av`),
`runs/voice-epoch-3/new-run` (`just voice`), and `.tmp/smoke` (`just smoke`).
Set `BENCH_OUTPUT=/path/to/run` to override the destination. Repeated `just smoke`
runs resume verified seeds; delete the directory for a fresh capture.

A full run requires a new destination, holds an exclusive host lock through
grading, and publishes the whole matrix by atomic rename only after every seed
passes. Start a failed full run again in a new directory.

## Diagnostics

Both `python3 -m runner` and `python3 -m runner.voice` accept repeatable `--adapter`,
repeatable `--seed 1|2|3`, `--keep-failed`, `--resume`, and `--cache PATH`.
Repeat `--profile` for Voice or `--scenario` for A/V to select multiple tests.
The runner takes the matching cells in matrix order, once each, and includes
Clean for every selected adapter. For A/V, combine
`--suite bufferbloat|livetok-parity`, `--scenario`, `--mode sender|receiver`,
and optional latency overrides (`--preset interactive|game-stream|screen-share|live-2s`,
`--min-latency-ms`, `--max-latency-ms`). An empty intersection is an error.

The runner checks Clean first for the selected rows and seeds. A relay or SFU
uses its shared sender Clean baseline even for a receiver run. Omitting `--seed`
selects all three.

```sh
quest gate nix develop --command python3 -m runner .tmp/av --suite livetok-parity --adapter moq-js-direct --mode receiver --seed 2
quest gate nix develop --command python3 -m runner.voice .tmp/call --adapter webrtc-chrome-tuned --profile nat-rebind --seed 1 --keep-failed
quest gate nix develop --command python3 -m runner.voice .tmp/call --adapter webrtc-chrome-tuned --profile nat-rebind --seed 1 --resume
```

Any filter, A/V latency override, `--keep-failed`, or `--resume` makes the run
diagnostic (a Voice latency override also requires a filter or another
diagnostic flag). Diagnostics never write `index.json`, grade one seed at a time, and
save each accepted directory immediately. Add `--resume` to reuse accepted seeds
after a failure: the runner compares evidence hashes in `.verified.json` and
rechecks the active MoQ source identity, profile, transport, impairment, and
grades. It re-measures changed seeds and refuses destinations containing
`index.json` or unexpected files inside a seed directory. Use a fresh
destination to compare different builds.

With `--keep-failed`, inspect `<output>.failed/work/` for raw captures,
timestamps, and manifests, and `work/evidence/` for the profile, host log, and
supervisor/adapter stderr. A/V keeps each role's manifest and scratch outputs
in `work/impaired/` or `work/peer/`. On a successful capture the runner moves
the receiver's media and timestamps to `work/` for grading. If verification
fails after grading, look in `graded/` for the grades, profile, host log,
merged adapter manifest, presentation, impairment report and wire series.
Voice also moves `backend.json` there. Stderr stays in `work/evidence/`. Each failure
gets its own suffix. These directories may hold large raw media files.

### Fast MoQ inner loop

Use `runner.quick` (`just quick`) when iterating on a local MoQ checkout. It
runs seed 1 for `moq-native-direct` on A/V (`clean`, `cellular-step`,
`av-bloat`) and `moq-js-direct` on the selected Voice epoch's clean,
blackout, reply, and NAT-rebind profiles.

```sh
nix develop --override-input moq path:../moq --command just quick
nix develop --override-input moq path:../moq --command just quick --suite av --baseline
python3 -m runner.quick .tmp/quick --resume --compare .tmp/quick-pinned
```

The MoQ JS adapters bundle the shell's prebuilt npm packages while the checkout's
`bun.lock` matches the pin. Otherwise they need the checkout's own: run
`bun install` there first. A `git+file:` override leaves out untracked files, so
also set `BENCH_MOQ_MODULES`:

```sh
nix develop --override-input moq git+file:///path/to/moq --command env BENCH_MOQ_MODULES=/path/to/moq just quick
```

Flags: `--suite av|voice|all`, `--epoch`, `--baseline` (adds `webrtc-chrome-p2p` /
`webrtc-chrome-tuned`), repeatable `--adapter`, `--cache PATH`, `--resume`,
`--keep-failed`, and `--compare PATH`. The run is diagnostic only, never writes `index.json`, still
enforces netem and Clean gates, and prints paired quality, coverage,
interruption, latency, and recovery metrics. A local flake override is accepted
for diagnostic runs and recorded in each runtime manifest, except for Voice
`moq-native-*` rows (which still build from a standalone `Cargo.lock` and
require the pinned `flake.lock` revision). Full matrix runs and publication
checks always require the exact `flake.lock` MoQ revision.

Each suite builds its selected adapters and prepares its references once. A
successful run writes `quick.json` in the output directory. Look up a metric
by suite, adapter, scenario (including `/sender` or `/receiver` for A/V), and
table heading. For example, `av` → `moq-native-direct` → `clean/sender` →
`vmaf` contains `{"old": 89, "new": 90, "delta": 1}` when comparing two runs.
Delta is new minus old. Missing values and unpaired deltas are null. Without
`--compare`, old and delta are null.

## Stamped references

The runners reuse read-only files under `$BENCH_CACHE_DIR/stamped/` (by
default `~/.cache/moq-bench/stamped/`). The key covers pinned media, stamping
code, durations and the Voice pilot chip length and seed. A hit checks every SHA-256
digest against the entry
manifest. An invalid entry or a change during capture aborts the run and
evicts the entry. The next run stamps fresh inputs. Each distinct A/V duration
is shared by all runs that need it. You can remove unused entries between runs.

## Batches

Both suites [capture a batch](batch.py) before starting any graders. Each
batch uses at most one worker per physical core and budgets 2 GB of available
memory per worker. No grader competes with a live capture.

- **A/V.** Each worker grades one capture. VMAF and x264 share the number
  of available physical cores divided by the worker count, rounded down to at
  least one, with the resulting budget split between them. Matched frames go straight to FFmpeg through pipes. Allow 4 GB per
  capture for raw media (2.9 GB at 70 s), temporary audio, and evidence. Eight
  workers need 32 GB free beyond the stamped inputs and past results.
- **Voice.** Each batch holds up to 64 captures, allowing 10 MB each for audio,
  logs, scratch, and evidence. Workers split the batch evenly; each loads
  Parakeet once and starts a fresh stream per call.
- **Failures.** All Clean captures are graded and gated before the first
  impaired capture starts, and never share a batch with one. A failed capture
  ends the run immediately, except a `ContendedHost` void, which a full run may
  rerun at most twice after the remaining captures in its phase finish. A failed
  grade ends the run after the rest of its batch is captured. Either way nothing
  is published.
- **Between captures.** Every grader process exits and every file is written
  back before the next capture starts.
- **Interrupts.** The kernel kills every grader with the runner. A run stopped
  by anything other than Ctrl-C leaves its staging directory (`tmp*`) beside the
  output; remove it manually after a manual run.

## Adapter contract

Install an executable at `adapters/<row>/run`. The runner starts it twice per
seed, once per role, in two network namespaces joined by a single `veth`. Each
namespace has its own loopback and no other route, so every packet between roles
crosses the impaired link. All file paths are absolute.

| Argument | Contract |
| --- | --- |
| `--role impaired\|peer` | The end of the link this process holds. `impaired` is the client; `peer` hosts the other peer, or the SFU/relay plus its unimpaired peer |
| `--mode sender\|receiver` | Whether the impaired role sends or receives media |
| `--local-ip`, `--peer-ip` | `10.231.0.1` and `10.231.0.2` for `impaired`, swapped for `peer` |
| `--control-dir` | Empty directory shared by both roles for signaling files, Unix sockets, and `origin.json` |
| `--input-video`, `--input-audio` | Sending role only. Read-only stamped Y4M and WAV, played in real time from a shared monotonic origin |
| `--output-video`, `--output-audio`, `--timestamps-out` | Receiving role only. Presentations, including gaps and repeats, per the [grader contract](../grader/README.md), timed as [below](#presentation) |
| `--min-latency-ms`, `--max-latency-ms` | Optional decoupled playout floor and skip ceiling in ms (diagnostic overrides or scenario presets). Adapters apply only bounds their stack enforces and report `latency_budget` with `null` for unsupported bounds |
| `--manifest-out` | Write this role's JSON observations below |

1. Signal through `--control-dir`, never across the link unless the protocol
   requires it. Publish files with an atomic rename. Reach the SFU or relay at
   `10.231.0.2` across the veth and at `127.0.0.1` locally (bind all addresses
   in the peer namespace).
2. The impaired role connects in both modes. Stock ICE gathers and selects the
   two `veth` addresses; never rewrite candidates.
3. As frame 0 starts playing, the sending role writes
   `{"origin_ms": <CLOCK_MONOTONIC in ms>}` to `origin.json` within 40 seconds
   of launch. The receiving role copies that number into `timestamps.json` and
   logs every capture time on the same clock (converting browser `performance`
   clocks first).
4. Drain the capture and exit zero within 20 seconds of the other role.

Only the supervisor receives the profile and scoring window, over stdin.
The runner keeps evidence outside the adapter workspace during capture.
Each role gets a separate manifest directory, home and temporary space.
Only `--control-dir` is shared for signaling. This separates the adapter
contract on a shared filesystem. Host isolation for untrusted code remains
the responsibility of the secretless measurement job.

The A/V runner passes only runtime paths from the host, sets UTC and the
C.UTF-8 locale, and traps build tools on `PATH` and via `ESBUILD_BINARY_PATH`.
Even a build attempt whose exit status the adapter ignores voids the capture.
Disable fallback paths and reject renegotiations that leave this contract.

If an adapter of either suite compiles or bundles anything, put that in an
executable `build` beside `run`. The runner runs it once before the first
capture, with network access.

The bottleneck always follows the media, so `mode` picks which side of a relay
or SFU is impaired. Symmetric direct rows (`direct`, `p2p`) run `sender` mode
alone; relays and SFUs run Clean once (`sender`) and impaired scenarios in both
modes; `moq-js-direct` (`direct-browser-server`) runs both modes everywhere.

### Runtime manifest (`adapter.json`)

Both roles report `adapter`, `mode`, `topology`, `transport`, and the versions of
the components they run. Shared observations must agree. The sender reports
encoder settings, quality limits, publisher reports and transmitted layers.
The receiver reports the decoder, native sizes, presentation timing, playout
bounds and relay catalog. Only `peer` reports the live relay or SFU process
as `server_pid` and the SFU's `simulcast.sfu_rids`. The runner checks ownership
before merging the observations into `adapter.json` and retaining the peer's
report under `peer`. A browser P2P example follows with that copy omitted.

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
  "decoded_sizes": {"1280x720": 1200},
  "receiver": {"presentation": {
    "refresh_ms": 16.6, "playing_refresh_ms": 16.7, "display_feedback_ms": -0.2, "scanout_ms": 16.6, "audio_output_ms": 30,
    "decoded_frames": 1200, "presented_frames": 1180, "estimated_frames": 20
  }}
}
```

- **Software codecs only:** the runner rejects hardware encoder/decoder backend
  names. MoQ JS reports `WebCodecs VideoEncoder` / `WebCodecs VideoDecoder`, so
  Chromium relies on `--disable-gpu`.
- **Codec metadata:** `h264_profile` is the six lowercase hex digits of the
  active H.264 `profile-level-id` (last played rendition on MoQ relay rows).
  `audio_bitrate_bps` records the final encoder target. `opus_mode` is `"voip"`,
  `"audio"`, or `null` when unavailable (or PCM in Voice).
- **Media hop:** P2P roles both report `ice_pair` and must mirror each other.
  MoQ reports its dial target in `hop.remote`. The runner fills in the complete
  `hop` from the bidirectional veth flow carrying the most bytes in the media
  direction. It requires the exact ports and addresses to match every selected
  pair and requires the byte floor on that flow independently of link totals.
- **Versions:** supply exact component versions or 40-char git SHAs for the
  registry's components; `moq` and `moq-relay` must match `flake.lock` (except
  in diagnostic local-override runs). Versions must stay constant across all
  seeds and scenarios.
- **WebRTC CPU limitation:** WebRTC senders report `quality_limitation_reason`
  and cumulative `quality_limitation_durations` from outbound video RTP stats
  (top-level for P2P, per simulcast layer for SFUs). `cpu_limited_pct` is the
  highest transmitting layer's `100 * cpu / (bandwidth + cpu + none + other)`.
  The runner voids Clean on any CPU limitation (`> 0`) and impaired captures
  above 2%. Every browser A/V row drains for 10 s plus its requested playout
  floor, including on Clean.
- **Native resolution histogram:** Every receiver reports `decoded_sizes`
  before scaling, matching every frame in `timestamps.json` including warmup.
- **Playout bounds:** For any requested bound, report all four requested and
  applied fields in `latency_budget`. Each supported bound must match exactly.
  Chromium WebRTC reports a null ceiling. Fixed-delay MoQ players report both
  applied bounds as null unless both requested bounds are equal.

### Presentation

Every graded time is when media reaches the user's screen and speaker.
`Row.presentation` in [matrix.py](matrix.py) states who adds the output device
delay (per mode via `ByMode` when the receiving end differs):

| Value | `timestamps.json` from the adapter | The runner |
| --- | --- | --- |
| `runner` | When the player hands each picture and buffer to its output (never add display/speaker delay) | Adds the reference device's delay |
| `browser` | Chromium's own presentation schedule, with delays in `receiver.presentation` | Changes nothing; refuses any other device |

The reference device is `[presentation]` in
[policy.toml](../profiles/epoch-1/policy.toml) (60 Hz display, 30 ms speaker,
±1 ms tolerance). [`presentation.py`](presentation.py) applies it:

- **Display:** each picture waits for the next 60 Hz refresh, then takes one
  refresh to scan out. Pictures sharing a refresh stay in order 1 µs apart.
  Seeds 1, 2, and 3 phase-shift the refresh grid by 0, 1/3, and 2/3 of a
  refresh from `origin_ms`.
- **Speaker:** each buffer sounds 30 ms after hand-off.

`presentation.json` records the applied delays (and raw hand-off timestamps) for
native rows, or the browser-reported delays. MoQ browser receivers report
`display_feedback_ms: null`, one full refresh of `scanout_ms`, and
`speaker_withdrawn_ms: 0`.

### Simulcast and ABR ladders

[`simulcast.py`](simulcast.py) requires SFU rows to report a `simulcast` object
read from the live sender and SFU (3 rungs, lowest first):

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
| `sdp_rids` | Send RIDs in negotiated `a=simulcast` and `a=rid` lines |
| `sdp_video_codecs` | Distinct lowercase negotiated video codecs, excluding RTX, RED, and FEC |
| `sfu_rids` | RIDs registered on the SFU's producer or track |
| `layers` | Video `outbound-rtp` stats per RID, lowercase MIME type |

An impaired sender uplink may leave consecutive top rungs dormant only if a
transmitting rung spent time limited by `bandwidth`.

Relay rows report a `ladder` object from the live catalog and session stats:
`catalog_renditions` (3 H.264 renditions ascending to 1280×720) and
`active_renditions` (`name`, `frames_sent`, `bytes_sent`). In sender mode, two
peer-side loopback exporters request the lower two rungs through the clip. On
Clean all three rungs must transmit and the lower two must advance in every
one-second `publisher_reports` entry (warmup included). An impaired upload must
transmit at least the lowest rung and may leave only consecutive top rungs
dormant. In receiver mode the player alone selects renditions, and Clean
requires 720p.

Report `encoded_bytes` under `up` (sender mode) or `down` (receiver mode),
counting encoded H.264 and Opus payload bytes offered to that leg before network
loss across all transmitted layers. The impaired sender reports `up`. In
receiver mode `peer` reports `down`, except on LiveKit where the impaired
receiver reads egress from RTCP sender reports.

### Link samples

Each A/V seed records `wire_series.jsonl` every 100 ms (warmup included) with
`time_ms` relative to frame 0 and cumulative `bytes`, current `backlog`, and
cumulative `drops` for both `up` and `down` outer queues. Both the timeline
chart and scored bitrate use these kernel readings at the start and end of
scoring.

### Bitrate demand

Each stack keeps the bitrates it ships (library default or published setup).
Below those ceilings, the stack's own congestion control decides.

| Row | Highest 720p | Start | Lower rungs | Opus | Set by |
| --- | ---: | ---: | --- | ---: | --- |
| Chrome P2P | 2.5 Mbps | 300 kbps | | 32 kbps | [libwebrtc](https://webrtc.googlesource.com/src/+/refs/heads/main/video/config/encoder_stream_factory.cc) |
| LiveKit | 1.7 Mbps | up to 1 Mbps | 450 and 160 kbps | 48 kbps | LiveKit SDK presets |
| mediasoup | 5 Mbps | 1 Mbps | 1 Mbps and 500 kbps | 32 kbps | [mediasoup demo](https://github.com/versatica/mediasoup-demo/blob/v3/app/src/RoomClient.js) (`videoGoogleStartBitrate: 1000`, `initialAvailableOutgoingBitrate: 1 Mbps`); Opus is libwebrtc's |
| MoQ native | 4 Mbps | 4 Mbps | relay: 1.4 Mbps and 400 kbps | `audio_bitrate_bps` | `moq` (codes the mono clip as stereo) |
| MoQ JS | 4 Mbps | 4 Mbps | relay: 1.4 Mbps and 390 kbps | 32 kbps | `@moq/publish` |
| MoQ JS Direct | 4 Mbps | 4 Mbps | | 32 kbps from browser, see `audio_bitrate_bps` from server | Sending end (`@moq/publish` or `moq`) |

On an uncongested link, part of a row's picture and audio quality reflects its
shipped bitrate rather than its transport. Read perceptual scores beside the
kernel's delivered (`link.bitrate_bps`) and offered (`link.offered_bitrate_bps`)
rates; each stack's `encoded_bytes` [counts different things](../publish/README.md#bitrate).

## Impairment

[`netns.py`](netns.py) creates the namespaces and one egress queue per direction
(`up` on `impaired`, `down` on `peer`), stacking up to three kernel stages:

| Stage | Applies |
| --- | --- |
| `tbf` at line rate | Splits UDP GSO buffers so each datagram gets its own loss draw |
| `netem` | `loss`, `delay`, and Gaussian `jitter` drawn from the cell's `seed`; line-rate `rate` prevents jitter reordering |
| `tbf` (or `netem` with `batch`) | `rate` and queue depth (`queue` at the current rate) |

Rates count whole Ethernet frames. `batch` releases at most `count` datagrams
per `window`, bounding the queue in 1200-byte packets. Voice uses a single
`netem` behind the GSO-splitting `tbf`. [`fixtures/tc.json`](fixtures/tc.json)
locks the exact `tc` commands of every profile in both suites.

Profile steps modify the last stage in place at `origin_ms + warmup_s + at`
without dropping queued packets. Both runners keep persistent `tc` (and `ip`)
processes open so live steps never wait to spawn a process.

The supervisor observes IPv4 transport headers throughout both roles' lifetimes
and records `flows` with protocol, interface, both endpoints and directional
wire bytes. TCP media also needs a matching established socket in each namespace
via `ss`. Capture fails if the observer loses packets. Only the impaired
namespace is checked for off-veth traffic. Its local services use reserved
loopback ports for the Chromium page (TCP 8000), LiveKit signaling (TCP 7880)
and native publisher reports (UDP 4444), each enabled only where used. The
peer namespace can serve a local relay or SFU leg.

`impairment.report.json` stores raw `ip -s link` and `tc -s qdisc` snapshots at
start, every step, and end, plus byte counts and scheduled/applied step times.
For `lossy-wifi` and `3g`, the media path uses `seed` and the reverse path uses
`seed ^ 0x5A17`; both seeds are verified against kernel readback.

In A/V schema 13 and later (current epoch 1: schema 14), `scored` holds raw `tc`
queue and `clsact` egress filter counters at warmup end and clip end:

- `verdict.offered_bytes`: pre-drop egress filter growth in the media direction
  (accepting up to one wire frame, `netns.FRAME = 1514` bytes, for unlocked
  `tc_fill_qdisc` read ordering).
- `verdict.scored_bytes`: post-drop growth in the outermost queue's `bytes` plus
  `backlog`, divided by `scored_ms`.

The runner voids any capture unless:

- Traffic flowed both ways and `>= 50%` of `encoded_bytes` crossed the media
  direction.
- Kernel readback matches the cell's profile name and seed(s).
- Every profile step and both `scored` readings applied in order, `< 1 s` late,
  with media flowing before and after.
- Media endpoints bound `10.231.0.1` and `10.231.0.2` and both roles agreed on
  `origin_ms`.

## Profiles and publication

[Epoch 1](../profiles/epoch-1/scenarios.toml) snapshots MoQ's built-in cellular,
near-zero, and `av-bloat` profiles (from
[d3aa92f](https://github.com/moq-dev/moq/tree/d3aa92f629852ccf31f52c1adbe9233c827f9b61))
plus the LiveTok-parity scenarios (`1500`-byte burst, `100 ms` queue, symmetric
propagation delay). The runner mirrors whole links when the bottleneck direction
flips. Wireless loss (`3g`, `lossy-wifi`) and Gaussian jitter (`cellular-step`,
`cellular-deep`) apply both ways, including ACKs and RTCP; only the media path
is rate-capped.

To add a scenario during an unpublished epoch: declare `[scenarios.<name>]` in
[scenarios.toml](../profiles/epoch-1/scenarios.toml), add its duration (and any
preset) in [policy.toml](../profiles/epoch-1/policy.toml), and add its label and
description in [catalog.json](../publish/catalog.json). After the first public
publication, profile or policy changes require a new epoch.

Every A/V scenario starts with a 30 s unscored warmup (`warmup_s` in
`policy.toml`, covering stock Chromium P2P's 24.25 s ramp to 720p), followed by
`duration_s` scored seconds (10 s for stationary scenarios; 30–40 s for dynamic
scenarios, with 10 s baseline before the step-down and 10 s after recovery).
Adapters receive one continuous clip and never learn the boundary.

Each `<adapter>/<group>/<scenario>/<mode>/<seed>/` directory stores raw
impairment, adapter, presentation, host, wire-series, grader report, timeline,
and `comparison.mp4` evidence. `index.json` aggregates seeds 1–3 with median,
inclusive IQR, min, and max (any missing seed yields `null`) and is renamed into
place only after verifying the full matrix and evidence hashes.

## Calibration and host evidence

Reproduce the neutral codec calibration with:

```sh
quest gate nix develop --command python3 -m runner.calibrate
```

On the 10 s 720p30 stamped clip, x264 `veryfast` `zerolatency` at 1.5, 2.5, and
4 Mbps scores ~85, 91, and 94 mean VMAF (100% coverage, 0 freezes). Epoch 2's
clip (`BENCH_AV_EPOCH=2`) scores ~86, 91, and 93, so both share a floor. Mono libopus
at 32, 48, and 64 kbps scores ~3.21, 3.59, and 3.72 ViSQOL MOS (100% coverage,
0 silence, 0 underruns).

Both suites share [`host.py`](host.py), which samples host CPU/idle/steal,
memory, and per-process CPU, run-queue wait (`wait_s`), and RSS every second to
`host.jsonl` (linking host `pid`/`ppid` to capture-namespace `ns_pid`). Two
rules void a capture on a contended host:

- **Idle:** two consecutive full 1 s intervals below 5% host idle (I/O wait and
  steal count as busy).
- **Wait:** any adapter thread spent `> 20 ms` (one Opus packet) of any 100 ms
  window runnable without a core. Waits come from `/proc/<pid>/task/<tid>/schedstat`
  scanned every 10 ms alongside thread sleep state (filtering Linux 6.12+
  sleep-booked waits). The rule ignores self-starvation (narrowed affinity,
  lowered priority, adapter using `> 95%` of host CPU alone, or waits longer
  than other processes ran during that interval unless the runner itself lost
  cores). Steal counts as busy for the idle rule and is recorded as `steal_ms`
  in `max_wait`.

A full run may rerun at most two `ContendedHost`-voided captures after waiting
for three consecutive quiet 1 s samples, recording each rerun in `index.json`
and run provenance. A third contention void aborts the run. Diagnostics never
retry.

Clean gates (`[clean]` in [policy.toml](../profiles/epoch-1/policy.toml)) check
objective capture integrity only: native 1280×720 on every scored frame, 720p
reached within warmup, frame/audio coverage, VMAF/ViSQOL floors, silence
ceiling, and non-null lip sync.

## Voice AI runner

Voice AI calls (`python3 -m runner.voice`, `voice-epoch-3`) share the batch,
host monitor, and Linux netem foundation above, with an audio-only adapter
contract, faster-than-real-time TTS synthesis verification, latency sweeps, and
echo-room testing. See [runner/voice/README.md](voice/README.md).
