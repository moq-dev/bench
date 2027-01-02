# Black-box grader

Shared media stamper and offline graders for A/V (epoch 1, schema 14) and Voice AI (epoch 4, schema 23).

Run from the repository root. The sender starts playing both stamped tracks
at the same monotonic clock reading, at 30 frames and 48,000 samples per
second. Keep the stamped directory unchanged for grading.

```sh
nix develop --command grader/stamp .tmp/source
# Capture the receiver into .tmp/capture using the contract below.
nix develop --command grader/grade .tmp/source .tmp/capture .tmp/result --warmup 0
```

Both directories contain `video.y4m` (8-bit planar 4:2:0) and `audio.wav`
(mono signed 16-bit PCM at 48 kHz). Record the receiver at presentation,
including repeats and silence.

### Picture size

Every capture is 1280×720. The receiver enlarges a smaller picture with a **bilinear** filter, each
plane on its own, and logs the size it decoded in `timestamps.json`. The grader never scales, and
refuses any other size.

VMAF depends on that filter: bicubic scores a 180p picture about 10 points higher. Its authors
[say](https://netflixtechblog.com/vmaf-the-journey-continues-44b51ee9ed12) to match the display's own
scaler, and to fall back to bicubic only when that is unknown. Here it is known:

- Chromium's compositor [samples video linearly](https://chromium.googlesource.com/chromium/src/+/main/components/viz/service/display/skia_renderer.cc).
  A screenshot of a 180p `<video>` or `<canvas>` enlarged by the pinned build is within 3 of 255 levels of
  this filter, and up to 28 from bicubic.
- `moq play` samples linearly in its window and enlarges its `--output-video` with the same filter.

## Timestamp contract

Add `timestamps.json` to the capture directory. This example describes
three displayed frames and two 960-sample audio buffers separated by
a 20 ms playout gap. Times are milliseconds on the same clock as the source.

Every time is on one plane: when the media reaches the user's screen and
speaker, display and speaker delay included. The grader cannot tell a hand-off
to the compositor or audio device from that, so the
[runner](../runner/README.md#presentation) puts every row on this plane.

```json
{
  "origin_ms": 20000,
  "video": [
    {"capture_ms": 20070, "width": 640, "height": 360},
    {"capture_ms": 20103.333, "width": 640, "height": 360},
    {"capture_ms": 20136.667, "width": 1280, "height": 720}
  ],
  "audio": [
    {"sample": 0, "capture_ms": 20090},
    {"sample": 960, "capture_ms": 20130}
  ]
}
```

`origin_ms` is the scheduled presentation time of reference frame and
sample zero. Latency includes sender scheduling delays. Log each displayed
frame in file order with the size its decoder produced, before any scaling.
No frame can exceed the canvas. Each audio entry gives
the zero-based WAV sample index and presentation time of the first sample
in a contiguous buffer. Start at sample zero, advance at 48 kHz and log a
new entry only at a real discontinuity, avoiding callback clock jitter.
For complete audio loss, supply an empty WAV with an empty audio log.
Timestamps must increase and buffers must never overlap. Keep the recording running through playout of the tail.

## Fixture

The cache defaults to `$BENCH_CACHE_DIR`, then `$XDG_CACHE_HOME/moq-bench`,
then `~/.cache/moq-bench` (override with `--cache`). Both downloaded and cached
bytes must match the SHA-256 pins in [stamp.py](stamp.py).

- Each A/V epoch names its picture as `clip` in its policy, and `--clip` picks
  one by hand. Both are ten seconds of lossless 720p24 FFV1, © Blender
  Foundation, [CC BY 3.0](https://creativecommons.org/licenses/by/3.0/).
  - `tears-of-steel`, from Epoch 2: two people talking on a bridge in one
    daylight take, [Tears of Steel](https://corpus.moq.dev/tears-of-steel-bridge.mkv),
    [mango.blender.org](https://mango.blender.org/).
  - `sintel`, Epoch 1: a dark scene with several cuts,
    [Sintel](https://corpus.moq.dev/sintel-face.mkv), [durian.blender.org](https://durian.blender.org/).

  FFmpeg repeats frames to 720p30 before assigning distinct IDs. The top 36 luma lines
  carry five copies of a 16-bit frame number above its CRC-16. At 180p
  each bit spans four pixels across and four (ID) or five (CRC) down.
  Vote on each bit across the five cell interiors. A failed CRC earns no
  frame credit and increments `video.unreadable_frames` for scored captures.
- [CA01_01.wav](https://github.com/google/visqol/tree/v3.3.3/testdata/clean_speech)
  from Google's ViSQOL test data repeats to fill the video. A deterministic
  6 kchip/s pilot at ±400 PCM units distinguishes repeats. Speech is scaled
  by 0.98 to leave headroom. The tracks are independent, so A/V offset
  measures transport timing relative to stamped media time.

The bridge clip is frames 661 to 900 of Xiph's
[lossless copy](https://media.xiph.org/tearsofsteel/tearsofsteel-1080-png/),
which lists each frame's SHA-256. With those PNGs in the current directory, this
writes the pinned bytes:

```bash
ffmpeg -framerate 24 -start_number 661 -i graded_edit_final_%05d.png -frames:v 240 \
  -vf "scale=1728:720:flags=lanczos+accurate_rnd+full_chroma_int:out_color_matrix=bt709:out_range=tv,crop=1280:720:268:0,format=yuv420p" \
  -colorspace bt709 -color_range tv -c:v ffv1 -level 3 -slices 4 -threads 1 -g 1 \
  -map_metadata -1 -fflags +bitexact -flags:v +bitexact tears-of-steel-bridge.mkv
```

Use `grader/stamp --duration 30 .tmp/source` for longer scenarios. The
stamper loops the raw clip before assigning unique frame IDs and generates
one continuous pilot for the requested number of whole seconds.
`grader/stamp .tmp/sources --durations 40 60 65 70` decodes once and writes
the same fixtures under `.tmp/sources/40`, `.tmp/sources/60` and so on.
Use a new or empty output directory. The stamper publishes all requested
lengths together after FFmpeg succeeds and the frame and sample counts match.

`grader/grade` accepts `--epoch <number>` to select the A/V epoch (defaulting to
the active epoch), plus `--drop-ms <ms>` and `--recovery-ms <ms>` (both
relative to source start, inside the scored clip) to compute sustained recovery
metrics on dynamic scenarios, and `--threads 1` to set the shared VMAF, FFmpeg
filter, and x264 budget for parallel grading (the budget is split between the
concurrent tools, and omitting it uses four VMAF threads and automatic encoder
threading; thread count can change encoded bytes
of `comparison.mp4` while preserving its frame count, report, and timeline).

## Output and formulas

The destination must be new or empty. It appears only after successful
scoring and rendering. All percentiles use linear interpolation. Missing measurements
are JSON null. Keep every conditional score with its coverage and interruption
metrics. Change the schema version before changing these formulas, and the
epoch too after the first public publication.

`--warmup <seconds>` leaves that much leading reference media unscored. It
defaults to zero and the runner always passes the epoch's `warmup_s`. Video,
audio and A/V sync cover only the frame IDs and source samples after it.

- **Startup** covers the whole run, in ms from `origin_ms`: the first valid
  frame ID, the first advancing ID decoded at 1280×720 and the earliest matched
  audio. `warmup_s` records the declared warmup.

- **Video** credits a frame only when its ID exceeds all earlier IDs.
  Repeated, reordered and looped frames stay in the timeline. Latency
  subtracts source time from presentation. Coverage divides advancing IDs by reference frames.
  The playout window spans the first to last new pictures plus one frame interval
  and any missing prefix or tail at the source rate. Ignore capture slack
  after the final source ID. After a warmup, the window opens at the warmup's
  end plus the latency of the last new frame shown before then (zero if absent),
  or of the first scored frame if lower. Effective FPS divides advancing scored
  IDs by the longer of this window and the scored source duration in seconds.
  Growing delay reduces FPS and draining a queue cannot raise it above 30.

  Use the [WebRTC freeze threshold](https://www.w3.org/TR/webrtc-stats/#dom-rtcinboundrtpstreamstats-freezecount)
  with the fixed source interval T = 1000/30 ms. A gap between advancing IDs
  qualifies at or above max(3T, T + 150 ms) = 183⅓ ms. Count the time after
  the first T of each qualifying gap inside the scored window, including
  any stall across warmup. Extend the last gap to the window end. For a
  missing prefix, place a virtual previous frame one T before the window.
  Report total frozen time divided by playout duration as a percentage,
  and the longest counted interval in ms. Timeline `freeze_ms` shows the
  excess so far on repeated or unreadable frames once the gap qualifies.
  `cadence_jitter_ms` is p95 of |gap − T| across consecutive advancing scored
  presentations, including stalls, or null with fewer than two. Delivering
  two of every three frames at their original times gives 33⅓ ms of jitter
  and zero freezes. LiveKit keeps its shipped 20 fps lower rungs.

  The resolution histogram counts the native size of every scored frame. libvmaf compares
  matched pairs in presentation order after
  removing 48 top rows from both images for the barcode and filter bleed.
  Report mean and p05 alongside frame coverage, freeze percentage and maximum.
  When `--drop-ms` and `--recovery-ms` are supplied, `video.recovery` reports
  `time_to_720p_ms` (from recovery until the first full 1 s window with at least
  15 fresh frames, all at 1280×720) and `time_to_latency_ms` (first full 1 s
  window with at least 15 fresh frames, all within 50 ms above the pre-drop p95
  latency, or `null` if no pre-drop baseline exists). Both report `0` if
  unbroken across the step, or `null` if recovery is not observed within the
  remaining scored window.
- **Audio** shares [Voice alignment](voice/align.py). Search for 40 ms
  anchors at 12 kHz after filtering to 300–5,000 Hz. Refine at 48 kHz,
  requiring each 10 ms step to have normalized correlation at least 0.5,
  RMS at least 32 and unbroken playout. A late packet breaks playback
  only if the clock waits at least 2 ms in total inside a step. Later
  steps carry a shorter wait in their latency. Voice Epoch 4 (schema 22 and later)
  rounds the total wait to nanoseconds before comparing, as playout does.
  A/V Epoch 1 and Voice Epochs 1–3 compare the raw floating-point value,
  which can fall just below 2 ms for an exact 2 ms wait. The alignment penalizes
  jumps to later repetitions, so repeating a lost packet's preceding
  pitch period is less likely to earn credit. A time-compressed crossfade
  can share playout only when speech without the pilot repeats at the
  removed pitch period. Waveform matches measure recognizable playout,
  not packet receipt. Concealment can still resemble real speech.
  Google ViSQOL 3.3.3 scores concatenated corresponding intervals using its
  full-band SVR model. Fewer than 45 analysis windows (960 ms) yields null.
  Count quiet playback intervals (RMS below 32 PCM units) independently
  between the first and last matches, extending by the missing prefix and
  tail. Include clock gaps and exclude warmup and post-roll. After a warmup,
  the window opens like video's, by the last match played before the warmup's
  end if that is earlier than the first scored match implies. With no scored
  matches, use the latency of the last warmup match, or else the reference
  duration starting at the first capture timestamp. Each consecutive quiet run is one underrun.
- **A/V sync** subtracts each advancing ID's video latency from audio latency at
  the same source time. Interpolate linearly between matched 10 ms steps.
  Use a lone match only within 5 ms, otherwise omit the pair. Positive means
  late audio and negative means late video. Report signed p05/p50/p95/p99,
  p95 of the absolute offset (`abs_p95`), and the fractions of paired observations within ±10 and
  ±45 ms, expressed as percentages.
- **Evidence** includes `timeline.jsonl` with one record per captured
  presentation, including its native size and `warmup` or `steady` phase. An
  unreadable frame is steady after the first scored ID or the warmup's end.
  `comparison.mp4` has the sender on the left, receiver
  on the right, receiver sound and a live timing overlay marked
  `WARMUP` or `SCORED`. The replay holds
  the last presented picture across gaps.

## Audio meters and listening estimates

A/V report v10 adds these fields to `audio` after warmup. Voice report v15
adds them to `uplink` and `downlink`. They describe the recording and never
gate Clean. Read MOS estimates with the same direction's coverage and silence.

- `clipped_samples` counts raw PCM16 samples at or beyond ±32767, including
  −32768. `true_peak_dbtp` measures the raw waveform at four times the sample
  rate using a polyphase windowed sinc. Values above 0 dBTP indicate that the
  reconstructed waveform exceeds full scale. Silence has no finite peak.
- For the other meters the grader subtracts the alignment pilot from matched
  samples, keeping unmatched sound inside the projected playout window. This
  excludes recorder lead-in and extra recording time while the opposite
  direction drains. Consecutive capture blocks play seamlessly
  across waits shorter than 2 ms. Each longer wait, including exactly 2 ms,
  contributes its duration in zeros.
- `clicks` counts isolated second-difference spikes. `buzz_ms` measures
  64-quantum blocks with a noise envelope that repeats every 128 samples.
  Both use the [MoQ detector's defaults](https://github.com/moq-dev/moq/blob/a2edfea521d64b10d706a3581bdf8a3c8c9a145f/test/audio-quality/clients/js/src/clicks.ts).
- `loudness_lufs` follows [ITU-R BS.1770-4](https://www.itu.int/rec/R-REC-BS.1770-4-201510-I/en).
  It averages K-weighted power over 400 ms blocks every 100 ms, excluding blocks
  at or below −70 LUFS or 10 LU below the first gated average. No qualifying
  blocks means a null result.
- `dnsmos_sig`, `dnsmos_bak` and `dnsmos_ovr` estimate speech, background
  and overall quality on a 1–5 scale without a reference. Fewer than 50 active
  10 ms frames (RMS at least 32 PCM units) yields three nulls. The grader
  low-passes and decimates to 16 kHz, tiles short clips to one 9.01 s window,
  and averages calibrated scores over non-overlapping windows. A remainder
  of at least one second adds one window ending with the recording.
- Only Voice AEC reports include `aec.aecmos_echo` and `aec.aecmos_deg`.
  Higher estimates mean less intrusive echo and less other degradation.
  The model hears the aligned speaker, simulated microphone (caller plus
  calibrated echo), and received microphone on the caller's clock, up to
  the model's first 20 seconds. Read both with double-talk speech coverage
  and uplink silence. A ducker can remove echo by suppressing the caller too.

Each grader process uses single-threaded CPU inference. The runner fetches
and verifies the unmodified weights in `~/.cache/moq-bench/perceptual/` before
parallel grading. The report records `dnsmos_model_sha256` and, for AEC,
`aecmos_model_sha256`. The publish shell needs neither weights nor ONNX Runtime.

- Microsoft [DNSMOS P.835](https://github.com/microsoft/DNS-Challenge/tree/82f1b17e7776a43eee395d0f45bae8abb700ad00/DNSMOS),
  `sig_bak_ovr.onnx`, [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/).
- Microsoft [AECMOS-48k](https://github.com/microsoft/AEC-Challenge/tree/7e07e700817c45c729566ebcb255a68faaf33e58/AECMOS/AECMOS_local),
  `Run_1668423760_Stage_0.onnx`, MIT.

## Voice scoring

Voice shares the tracking and late-packet rules above.

- **Tracking** ([align.py](voice/align.py)) correlates 10 ms steps between 300 Hz and 5 kHz,
  where Opus `voip` keeps the waveform. Each step needs its own playout and a normalized
  correlation of at least 0.5. When a jitter buffer removes a pitch period, the steps
  inside the crossfade count only if the unstamped speech repeats at exactly that lag with
  a correlation above 0.9, the rule NetEq itself uses.
- **Silence** counts only where the unstamped reference speaks, so discontinuous
  transmission in a pause is free. A stall counts against the speech it interrupts.
  `audio_coverage_pct` still covers every step, pauses included, but is not a Clean gate.
- **Lateness** is that of the last 10 ms of speech the agent received. `end_of_turn_ms` dates it from
  the agent's playout, and `speech_arrived_ms` from when the agent received the whole chunk that
  holds it. The second is never larger, and both are null when 200 ms or more of the ending is missing.
  Epoch 3 also takes the speech's place inside its chunk for a wait, so rows that log `received` score
  up to 20 ms better than browsers there. Epoch 4 subtracts only the time that the chunk with the
  speech's end spent queued, so the two are equal when nothing waits.
- **Agent playout** in Epoch 4 is worked out by [clock.py](voice/clock.py) from each chunk's arrival and the agent's
  observed `min_latency_ms`. The first chunk waits for the floor, counted from the earliest arrival, and each
  later one until it arrives and the one before it ends. The agents of Epoch 3 log that clock themselves.
- **Downlink ViSQOL** uses Google's 16 kHz speech mode for every row. The 48 kHz audio mode
  scored lossless 24 kHz PCM16 below 32 kbps Opus: about 4.65 without the pilot and 2.5 with
  it, although the replies hold under 0.001% of their energy above 12 kHz. Both sides keep the
  pilot. Cancelling it left a codec residue: on the first reply, 16 kbps Opus then scored 3.56 and clean
  32 kbps VOIP, played 10% faster, only 3.44.
- **AEC** builds the echo from everything the speaker played, including before the caller
  speaks. The reply must lead the caller by the policy's `far_lead_ms`, within 100 ms, and
  the microphone recording must span every scored step.

## Voice corpus

`grader/voice/grade REFERENCE CAPTURE OUTPUT` scores both directions concurrently.
For multiple calls, `grader/voice/grade --batch jobs.json` takes a nonempty JSON
array of `[reference, capture, output]` path triples relative to the working
directory or absolute. It grades them in order with a shared recognizer and
stops at the first failure. Each completed output is atomic. The runner stages
the whole batch before publishing.

`grader/stamp --voice` fetches the manifest and audio pinned in [stamp.py](stamp.py). Published
objects never change: a new prompt or manifest gets a new URL, pin and `schema_version`.
`report.json` and `transcript.json` record `corpus_manifest_sha256`. Grading rejects a fixture stamped from another manifest.
The stamped `corpus.json` must specify `pilot_seed`, `pilot_amplitude`,
`pilot_chip_samples` and `pilot_chip_rate_hz` for the epoch.

Each capture needs `audio.wav`, `timestamps.json`, `downlink.wav`, `downlink_timestamps.json`
and `metadata.json`. Metadata names the `scenario`, `uplink_asset_id`, `downlink_asset_id`
and, for a nonempty reply, `burst_origin_ms`. For `aec`, include `rir_asset_id`, `far_lead_ms`, `acoustic_delay_ms`,
`enr_db` and `render_tap: true`. For `nat-rebind`, supply the measured `rebind_ms` and use
a caller asset with `word_timestamps_ms`. An empty reply is accepted only for an
unrecovered Voice Epoch 4 or later call. The grader requires `backend.json` to identify
`nat-rebind` and `adapter.json` to show an empty `agent.tts_handoff_ms` list. It scores
the entire reply as silent.

`conversation.wav` places what the agent received on the caller's clock, so late speech sounds
late for every stack. `reply.wav` and `reply-timeline.jsonl` do the same for the reply, counted
from the agent's first hand-off. The [Voice runner](../runner/voice/README.md#voice-timing) describes both planes.

- `word_timestamps_ms` holds one onset per normalized word, from the pinned recognizer's
  token times on the original recordings.
- `caller-turn-02` is the first LibriTTS `test-clean` clip, in path order, that met a
  [filter posted before any recognition](https://github.com/moq-dev/bench/pull/70#issuecomment-8015479536)
  and that `v2-int8` and `v2-fp16` both transcribed perfectly: raw, Clean, 24 kHz PCM16, and
  Opus `audio` and `voip` at 32, 48 and 64 kbps. The previous prompt's "Van" was heard as "Fan".

## Voice calibration

`grader/voice-calibrate` checks the Voice graders without any contender adapter.
It prints Markdown tables, writes `.tmp/voice-calibrate/verify.json` (override with
`--output`) and exits nonzero on failure. The `voice-corpus-live` gate invokes
`--all-epochs`, which writes one report per selectable epoch such as
`.tmp/voice-calibrate/verify-epoch-<n>.json`.

```sh
nix develop --command grader/voice-calibrate --verify             # the active epoch
nix develop --command grader/voice-calibrate --verify --epoch <n>  # an active or staged epoch
nix develop --command grader/voice-calibrate --verify --all-epochs # active and staged epochs
```

Voice policy, pilot, and calibrator changes must also run `just ci` (or
`just voice-verify`) on `x86_64-linux` before merge. The gate runs on every
eligible host, while this host-specific check catches floating-point and
ViSQOL alignment regressions that can differ across architectures.

It grades the whole pinned corpus with the live recognizer: Clean twice, Opus and
24 kHz PCM16 round trips, pilot cancellation, and impairments that must lower the scores. Jitter-buffer time
stretch must keep its coverage and reply quality, while Opus concealment, repeats, noise, silence
and splices must fail Clean. Replies through 16 kbps Opus or the 300-3400 Hz telephone band must
score below the Clean ViSQOL floor. `just voice-verify` runs it through `quest test`, and the gate tier
runs it when the Voice graders or corpus pins change.

The verifier also compares real speech with clock jitter, stalls, clipping,
time stretch, concealment and zero-filled loss. In the small room it compares
oracle and linear cancellation, a 95% ducker and uncancelled echo. It checks
that repeated Clean and AEC grades yield byte-identical evidence.

The PR suite (`nix develop --command just check`) generates its own media
offline and exercises the production scorers. Nix also checks ViSQOL against
Google's 48 kHz guitar/AAC and transcoded speech conformance vectors.
