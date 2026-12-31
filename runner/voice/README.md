# Voice AI runner

Run from the repository root on a dedicated Linux benchmark host (same
prerequisites as the [shared runner](../README.md): unprivileged user
namespaces, iproute2 >= 6.7, Linux kernel >= 6.13).

The full matrix is defined in [`matrix.py`](matrix.py) and
[`profiles/voice-epoch-3/policy.toml`](../../profiles/voice-epoch-3/policy.toml)
(epoch 3, schema 20, the `active` one in [`epochs.toml`](../../profiles/voice/epochs.toml)):

```sh
quest gate nix develop --command python3 -m runner.voice runs/voice-epoch-3/new-run
quest gate nix develop --command python3 -m runner.voice .tmp/call --adapter webrtc-chrome-tuned --profile nat-rebind --seed 1
```

Diagnostic flags (`--adapter`, `--profile`, `--min-latency-ms`,
`--max-latency-ms`, repeatable `--seed 1|2|3`, `--keep-failed`, `--resume`,
`--cache`) follow the same rules as [runner/README.md](../README.md#diagnostics):
any filter, `--seed`, `--keep-failed`, or `--resume` makes the run diagnostic
(omits `index.json`, grades one seed at a time, and runs Clean first). A Voice
latency override also requires one of those diagnostic flags; full publications
refuse bound overrides, use the epoch policy's own limits (`0 ms` min, `750 ms`
default max plus the `150 ms` and `3000 ms` sweep), and publish atomically only
after every seed passes.

## Metrics and epochs

[`profiles/voice`](../../profiles/voice) is the only list of either. The grader, this runner, `just quick`, the
publisher, static reports, synthetic data and the site all read it through
[`registry.py`](../../grader/voice/registry.py), or on the site `src/lib/voice/registry.ts`.

- **Add a metric:** compute it in `grader/voice/score.py` and declare it in
  [`schema.toml`](../../profiles/voice/schema.toml), whose header explains every setting. `since_schema` is the
  report schema that introduces it. Published epochs never gain one, so stage an epoch for it first.
- **Stage an epoch:** add its policy folder and its entry in
  [`epochs.toml`](../../profiles/voice/epochs.toml), and set `staged`. `--epoch <n>` on `runner.voice`, `publish` and
  `grader/voice-calibrate` then restarts the command in that epoch, and `BENCH_VOICE_EPOCH` carries it to every
  child process. A staged epoch can't be published, and `publish report` and the site show it only while it is selected.
- **Cut over:** move `active` to it and remove `staged`. Retired epochs stay listed so that their runs stay readable.

## Adapter contract

The runner executes `adapters/voice-<dir>/run` twice per seed (`--role agent`
and `--role caller`) inside two isolated namespaces joined by `veth-c` (caller)
and `veth-a` (agent). Flags are assembled in [`network.py`](network.py). Each
role receives only its own read-only WAV in a private input directory and its
own output directory. A separate temporary control directory carries only
coordination messages between the roles.

- `--adapter <row>`, `--role agent|caller`, `--call-mode normal|cold-connect|aec`
- `--min-latency-ms`, `--max-latency-ms`, `--tts-speed`
- `--input-audio <absolute-wav-path>`, `--peer-audio-ms <duration-in-ms>`
- `--output-dir`, `--control-dir`
- `--bind-ip`, `--impairment-endpoint`
- `--manifest-out`, `--events-out`
- Only the AEC caller gets `--aec-rir-wav` and `--aec-params` (JSON with
  `acoustic_delay_ms`, `far_lead_ms`, `enr_db`, and runner-computed `echo_gain`).

Neither role receives a scenario name, `profile.toml`, `corpus.json`, runner
evidence, or the other role's input or output. The runner stamps `scenario`,
`scenario_kind`, asset IDs, AEC policy fields, and observed rebind timing into
merged metadata. Roles may report runtime observations such as `burst_origin_ms`
and `render_tap`. Supplying a runner-owned key invalidates the call.

The runner gives each role its own scratch space, an allowlisted environment
and a PATH that rejects build tools during capture. Only the MoQ JS agent may
use Bun to run its prebuilt bundle. This isolates the files and arguments
passed to each role. The roles still share the host filesystem.

1. **Coordination and sockets.** Use `--control-dir` for harness coordination
   (port discovery, turn events). WebRTC offers, answers, and reconnects cross
   the impaired veth. The agent binds `--impairment-endpoint` at port 0, flushes
   one JSON line (`{"ready":"10.231.0.2:<port>"}`), and serves media. The caller
   connects to that endpoint; every media packet crosses the veth. Both roles
   exit zero after drain.
2. **Codecs.** Every Opus row negotiates 48 kHz mono Opus at 32 kbps. Only
   `ws-pcm16` negotiates raw 24 kHz mono PCM16 binary frames.
3. **Call modes.** `--call-mode normal` covers clean calls, blackouts, and NAT
   rebind. `cold-connect` speaks while dialing. `aec` plays the reply first and
   the caller interrupts `far_lead_ms` after the reply starts playing.
4. **Observations.** Each role writes `--manifest-out`, `--events-out`, and
   `<role>.metadata.json` alongside uplink (`audio.wav`, `timestamps.json`) and
   downlink (`downlink.wav`, `downlink_timestamps.json`) captures. Shared fields
   must agree. [`contract.py`](contract.py) merges and validates both roles.
   - Both report adapter, transport, topology, codec, negotiated codec, sample
     rate, channels, bitrate, software encoder and decoder backends, `opus_mode`,
     latency bounds, and exactly the component pins for their role in
     [`matrix.py`](matrix.py). Full runs require the MoQ revision in `flake.lock`.
     Live roles must omit the `synthetic` marker.
   - Agent reports `local` socket, `encoded_bytes.down`, `tts_handoff_ms`,
     ordered `peer_history` on every call, and `server_pid` when hosting a relay
     or SFU.
   - Caller reports `encoded_bytes.up`, `hop` (or `ice_pair`), `media_interface`
     (`veth-c`), `aec_mode`, and playout settings. Epoch 4 browser `aec` rows
     also report the complete `capture_settings` object from
     `MediaStreamTrack.getSettings()`, including boolean
     `echoCancellation`, `noiseSuppression`, `autoGainControl`, and
     `voiceIsolation`, plus positive integer `sampleRate` and `channelCount`.
   - The runner checks each selected tuple against the observed veth flows.
     For MoQ JS, Chromium reports the dial target and the supervisor supplies
     the local socket, interface and both histories, including on Clean. TCP
     media must also be established at both ends. WebRTC signaling carries
     no weight toward the media byte floor.
   - WebRTC-UDP roles report a non-empty `signaling` list of
     `{local, remote, monotonic_ms}` live-socket observations (both roles for
     P2P). Epoch 3 and recovered Epoch 4 calls require a post-rebind entry at or after `rebound_ms`
     on `nat-rebind`. An Epoch 4 stack may never reconnect.
     Both roles report matching `sdp_features`. Each tuned Chrome endpoint
     provides `red_media` showing redundancy on at least half the media packets,
     excluding padding.
   - Anchor events (`utterance_started`/`speech_started` for uplink profiles,
     `first_audio` for every row) carry host `CLOCK_MONOTONIC` timestamps in ms
     (convert browser `performance.now()` first) and must fall within the run.
5. **NAT rebind.** On `nat-rebind`, the supervisor rotates the caller's veth IP
   mid-turn. The runner reads back the assigned address and counts migration
   only when a bidirectional media flow moves to the new caller IP. The caller
   finishes its turn before the agent replies.
   - **Epoch 3** requires a positive live-flow transition count (`rebinds >= 1`),
     so a stack that never reaches the agent from the new address voids its run.
     The caller waits for recovery however long it takes.
   - **Epoch 4** grades the shipped stack's recovery. Adapters do not watch the
     interface or run reconnect loops. When Pion or Chromium reports an ICE
     disconnect, the P2P adapter invokes WebRTC's standard ICE restart.
     The runner passes the policy's
     `recovery_timeout_ms` as `--recovery-timeout-ms`, counted from the end of the
     caller's turn. If the turn has not reached the agent by then, the caller gives
     up, the agent never replies (`tts_handoff_ms: []`), and `downlink.wav` is
     empty. The grader scores that reply as 0% covered and 100% silent.
     - `rebinds` may be `0` when the agent never sees the new address. A stack can
       also move (`rebinds >= 1`) but get there too late.
     - `caller.json` reports `rebind_detected_monotonic_ms`, when the stack itself
       noticed the change, or `null`. `backend.json` publishes it as
       `rebind_detected_ms` from the start of the turn, whether or not the call
       recovered.
     - `rebind_verified` and `rebind_ms` hold the kernel's own proof of the change,
       and every run needs them.
     - Only what the reply would have shown may be missing: the caller's decoder
       backend, the agent's encoder backend and `encoded_bytes.down`. An empty reply
       without this evidence still voids the run.

## Synthesis and blackouts

Every agent synthesizes its reply on the policy's shared schedule
(`tts_speed = 6`, matching Kyutai's streaming
[Pocket TTS](https://github.com/kyutai-labs/pocket-tts/blob/796abfa0037a4172e9334566b3cfbf6df8eec240/README.md)
on a laptop CPU): 20 ms chunk `i` exists `i * 20 / tts_speed` ms after chunk 0
(so the 8.09 s reply is synthesized in 1.35 s). The agent stamps every chunk
before transport backpressure (`tts_handoff_ms`) and emits `first_audio` on
chunk 0. The runner voids a capture if any chunk is handed off early, missing,
`> 100 ms` behind at the median, or stalled `> 500 ms`.

All Voice blackouts drop 100% of packets in both directions (verified by kernel
readback at each transition), while keeping the rate cap on the direction under
test. On `tts-blackout-*`, loss begins 500 ms after `first_audio` (when 37% of
the reply exists). From Epoch 4, `tts-blackout-*-start` begins it at
`first_audio` instead. The step lands a few milliseconds later, so the first
chunks may beat it, and `downlink.ttfa_ms` is read beside
`downlink.added_delay_ms`. On the later dropouts:

- **MoQ and WebSocket Opus** send chunks as synthesized, so the player already
  holds ~2.5 s of speech when loss begins; later speech queues until the link
  returns.
- **`ws-pcm16`** synthesizes 2.3 Mbps into a 1 Mbps downlink, so the player
  holds under 0.8 s.
- **WebRTC** feeds a live media track at real-time pace, so hand-offs follow
  real time and the player loses what plays during the blackout.

A `clsact` counter in front of the agent's `netem` queue proves the blackout hit
live traffic: packets must be dropped and at least 50% of the reply's encoded
bytes must still be sent after loss begins (`unsent_share` and `raw.blackout` in
`impairment.report.json`).

`aec` runs only on browser rows (`VoiceRow.aec`, where `presentation == "browser"`).
Chrome and LiveKit use libwebrtc's AEC3. MoQ JS runs uncancelled as the
`aec_mode: "off"` reference in staged Epoch 4, with its complete
`MediaStreamTrack.getSettings()` object recorded in `capture_settings`.
Active Epoch 3 bundles retain `aec_mode: "browser-baseline"`. Non-browser rows
reject `aec`.

Each profile step records due and applied times and is voided if `>= 1 s` late.

From Epoch 4, each seed starts its blackouts at its own locked offset
(`uplink_blackout_start_offsets_ms` and `tts_blackout_after_ttfa_offsets_ms`),
so seeds do not all meet TCP's 200 ms retransmission timer at the same point.
Those captures also record `anchor_ms`, and the verdict recomputes both steps
from the policy and seed, never from `profile.toml`.
A scenario may override the list: `tts-blackout-*-start` holds every seed at 0,
because no seed can start before the reply does.

## Latency budgets and schemas

Epoch 4 caller tests (except `aec`) run at three `max_latency_ms` limits: 1000 ms
under the base name, plus 100 ms (`<test>-max-100`) and 5000 ms
(`<test>-max-5000`). Epoch 3 retains its published 750, 150 and 3000 ms names, generated by [`matrix.py`](matrix.py) from
`swept_max_latency_ms`. Rows with `VoiceRow.budgeted` false skip the sweep
because they have no skip ceiling to set. The runner refuses duplicate
`(link, steps, direction, aec, max_latency_ms)` scenarios.

- `max_latency_ms` reports the live skip ceiling enforced by the receiver.
  Chromium's `jitterBufferTarget` is a floor only, Pion has no queue cap, and
  TCP delivers every byte in order, so all WebRTC and WebSocket rows report
  `max_latency_ms: null` (browser WebRTC rows also report `buffer_wait_ms`).
- `min_latency_ms` reports the live playout floor applied by the receiver (the
  requested floor defaults to `0 ms`; stacks report `null` when they apply no
  playout floor).
- Voice schema 16 and later pairs `uplink.end_of_turn_ms` with
  `uplink.trailing_lost_ms` (unreceived active 10 ms steps after the last
  received speech, excluding pauses). `end_of_turn_ms` is `null` if no speech
  arrived or `trailing_lost_ms >= 200 ms`.
- Voice schema 20 and later (current epoch 3) adds `uplink.speech_arrived_ms`
  for the same 10 ms of speech: when the stack delivered that chunk to the
  agent, before real-time playout of queued audio ahead of it. Speech arriving
  in a late burst scores lower on `speech_arrived_ms` than on `end_of_turn_ms`,
  so neither is quoted alone. Both are `null` together when `>= 200 ms` of the
  ending is missing.
- Voice schema 21 (staged epoch 4) adds `downlink.added_delay_ms`: the peak
  delay of the reply speech that arrived, less the delay of the first of it. It
  is `0` for an unbroken reply, and `null` when no speech arrives and on `aec`.
  A stack that skips late speech adds little and loses more, so it is never
  shown without reply coverage and gaps, and it gates nothing.
- Voice schema 22 (staged epoch 4) rounds each step’s total wait to nanoseconds
  so an exact 2 ms wait always breaks that step during alignment.

Clean gates apply to the `clean` scenario in Epochs 2 and 3. From Epoch 4 they also
apply to `clean-max-*`, and every Clean cell of a run passes before an impaired one starts.

## Impairment and netem

Voice uses the same unprivileged Linux `veth` + `tc netem` backend as A/V,
putting each direction's profile in one `netem` stage behind a line-rate `tbf`
parent (`gso_max_segs 1` stops TCP GSO batches; `tbf` splits `UDP_SEGMENT`
batches so every queue entry is at most one 1514-byte Ethernet frame).
[`impairment.py`](impairment.py) enforces the 50% directional byte floor against
encoded media, and `network.py` logs media veth counters to
`wire_bytes_series.jsonl` every 10 ms.

## Opus mode

Every Opus row uses its stack's own speech setting (`voip`), except the MoQ JS
agent reply:

| Row | Caller to agent | Agent to caller |
| --- | --- | --- |
| `webrtc-chrome-*`, `webrtc-livekit-sfu` | `voip` (libwebrtc's fixed mono choice) | Same |
| `webrtc-pion-p2p`, `ws-opus` | `voip` (verified via `OPUS_GET_APPLICATION`) | Same |
| `moq-native-*` | `voip` (`Kind::Voice`) | Same |
| `moq-js-*` | `voip` (`kind: "voice"`) | `audio` (`@moq/browser` libav.js [ignores `opus.application`](https://github.com/moq-dev/moq/issues/13582)) |

`voip` high-passes below ~100 Hz while `audio` keeps it. On this corpus at
32 kbps, the mode alone is worth ~0.04 ViSQOL MOS on Clean and ~0.05 across
`tts-blackout-*` in favor of `audio` (and moves neither WER nor entity
accuracy). The grader's pilot fills corpus pauses, so MoQ DTX still sends every
packet.

## Voice timing

Replies are timed when the caller hears them on the shared 30 ms reference
speaker ([A/V presentation](../README.md#presentation)). Uplink turns are timed
at agent hand-off with no device delay (an agent feeds an ASR, not a speaker).
[`presentation.py`](presentation.py) applies this before grading using
`VoiceRow.presentation`:

| Value | `downlink_timestamps.json` from the caller | The runner |
| --- | --- | --- |
| `runner` | When the player hands each buffer to output | Adds 30 ms |
| `browser` | When Chromium plays the buffer, with `presentation: {"audio_output_ms": 30}` in the manifest | Changes nothing; refuses any other device |

- Agent `timestamps.json` holds hand-off times in `audio` (including Chromium
  agents, but see the staged Epoch 4 below); an agent manifest with `presentation` voids the run. A clock wait
  `>= 2 ms` inside a 10 ms step breaks playback per the
  [grader rules](../../grader/README.md#output-and-formulas).
- An agent that queues speech behind what it is still playing also logs
  `received`: when its stack delivered each chunk, as
  `{"sample": <first 48 kHz sample>, "received_ms": <monotonic ms>}`. The
  grader reads `uplink.speech_arrived_ms` from it (chunks are consumed in
  order, so an overtaking chunk counts from the later timestamp). Chromium
  hands audio over only as it plays, so `VoiceRow.browser_agent` rows log no
  `received` array and both numbers are equal; the runner rejects a capture
  that logs `received` on a browser-agent row or omits it on another.
- From staged Epoch 4 (schema 21), `received` replaces `audio` for those agents. They run no
  48 kHz playout clock, and the runner rejects one that logs it. The harness makes that clock in
  [`grader/voice/clock.py`](../../grader/voice/clock.py) from the arrivals and the floor in
  `agent.min_latency_ms`, the same way for every row. Pion's queue still drops
  packets that come after their turn, because Pion has no jitter buffer.
- Read `audio_output_ms` from a running `AudioContext.outputLatency`. Chromium
  rounds it to 1 ms with microphone permission and 8 ms without, so grant
  permission.
- Both captures are required and every block must fall inside the run on
  `CLOCK_MONOTONIC` (a capture may start before `origin_ms`).
- In `aec`, a browser caller may play into the simulated room device and report
  `presentation: {"device": "room"}`; the runner moves nothing so echo timing
  stays intact, and `ttfa_ms` / downlink `latency_ms` are `null`.
- `first_audio`, `tts_handoff_ms`, `burst_origin_ms`, and
  `downlink_timestamps.json`'s `origin_ms` all mark the synthesizer's first
  hand-off with no device delay.

`presentation.json` records both planes, the applied/observed delays, and
`active_ms` (bounding the resource window from the first turn's origin through
the last audio sample in either direction). When the caller hangs up without
a reply, the resource window ends at the last observed agent hand-off. The
grader still plays queued speech on the reference clock, which can extend
past the end of the live call.
