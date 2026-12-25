# Black-box grader, epoch 1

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

The cache defaults to `~/.cache/moq-bench` (override with `--cache`). Both
downloaded and cached bytes must match the SHA-256 pins in [stamp.py](stamp.py).

- [Sintel](https://corpus.moq.dev/sintel-face.mkv), © Blender Foundation,
  [durian.blender.org](https://durian.blender.org/), [CC BY 3.0](https://creativecommons.org/licenses/by/3.0/).
  MoQ's ten-second lossless FFV1 talking-head clip is 720p24. FFmpeg repeats
  frames to 720p30 before assigning distinct IDs. The top 36 luma lines
  carry three copies of a 16-bit frame number and CRC-16. Majority voting
  corrects a damaged copy. An invalid CRC counts as a missed frame.
- [CA01_01.wav](https://github.com/google/visqol/tree/v3.3.3/testdata/clean_speech)
  from Google's ViSQOL test data repeats to fill the video. A deterministic
  6 kchip/s pilot at ±400 PCM units distinguishes repeats. Speech is scaled
  by 0.98 to leave headroom. The tracks are independent, so A/V offset
  measures transport timing relative to stamped media time.

Use `grader/stamp --duration 30 .tmp/source` for longer scenarios. The
stamper loops the raw clip before assigning unique frame IDs and generates
one continuous pilot for the requested number of whole seconds.

## Output and formulas

The destination must be new or empty. It appears only after successful
scoring and rendering. `report.json` contains `schema_version: 9` and
`epoch: 1`. All percentiles use linear interpolation. Missing measurements
are JSON null. Keep every conditional score with its coverage and interruption
metrics. Change the schema version before changing these formulas, and the
epoch too after the first public publication. Version 4 moved the native rows to
the user's screen and speaker, so their latency and lip sync do not compare with
version 3. Version 5 fixed the [picture size](#picture-size), so VMAF does not compare with version 4 for a
capture that never reached 720p. Versions 6 and 7 changed no formula here. Since 6, bundles also count the bytes sent
during the scored seconds. 7 dropped tests from the A/V matrix.
Version 8 stopped counting a 10 ms step as lost for a wait under 2 ms inside it, which raises
`audio_coverage_pct` on rows whose players log when they hand over each packet. That step
now also counts toward audio latency, ViSQOL and A/V sync.
Version 9 changed no scoring formula: it added workload scenarios with decoupled `min_latency_ms` / `max_latency_ms`
bounds, harmonized adapter codec/flag/rebind fairness, and removed subjective lip-sync and cadence Clean gates.

`--warmup <seconds>` leaves that much leading reference media unscored. It
defaults to zero and the runner always passes the epoch's `warmup_s`. Video,
audio and A/V sync cover only the frame IDs and source samples after it.

- **Startup** covers the whole run, in ms from `origin_ms`: the first valid
  frame ID, the first advancing ID decoded at 1280×720 and the earliest matched
  audio. `warmup_s` records the declared warmup.

- **Video** credits a frame only when its ID exceeds all earlier IDs.
  Repeated, reordered and looped frames stay in the timeline. Latency
  subtracts source time from presentation. Coverage divides advancing IDs by reference frames.
  Effective FPS divides advancing IDs by the time between first and last new frames plus one frame interval
  and any missing prefix or tail at the source rate. Ignore capture slack
  after the final source ID. A freeze is the excess over one frame interval
  between advancing IDs or up to this end, including reduced cadence.
  Report total frozen time as a percentage and the longest excess in ms.
  After a warmup, the window opens at the warmup's end plus the latency of
  the last new frame shown before then, or of the first scored frame if lower.
  A stall that began earlier counts from there, even if its backlog arrives
  in a burst. With no earlier frame, a missing prefix is also a freeze.
  The resolution histogram counts the native size of every scored frame. libvmaf compares
  matched pairs in presentation order after
  removing 48 top rows from both images for the barcode and filter bleed.
  Report mean and p05 alongside frame coverage, freeze percentage and maximum.
- **Audio** uses normalized cross-correlation of 100 ms anchors at 6 kHz
  (up to four peaks at or above 0.5), refined at 48 kHz. Evaluate offsets
  from the current and neighboring anchors for each 10 ms interval. Require
  unbroken playback, RMS of at least 32 and normalized PCM correlation
  of at least 0.5. A late packet breaks playback only if the capture clock waits 2 ms or more
  in total inside an interval. Later intervals carry a shorter wait in their latency. The highest
  total correlation in non-overlapping playback order resolves repeats. Each match contributes latency and source coverage.
  A player that makes up missing speech closely enough gets credit for it, in every row.
  NetEq, Chromium's player, repeats the last pitch period, which passed for 32 to 41% of the
  lost audio at 5% random loss, 20% when packets were lost three at a time and 11% for ten
  ([measured](https://github.com/moq-dev/bench/blob/aff556a/adapters/webrtc-str0m-p2p/README.md#made-up-audio)
  with a port of NetEq). Missed audio around the gaps outweighed it, so coverage stayed below
  the share of packets received.
  Voice references may end in a partial 100 ms block. Its 10 ms intervals also
  search within 100 ms of the nearest known offsets and pass the same checks.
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
  the nearest 10 ms source interval. Positive means audio is late. Report
  signed p50/p95 and the fractions of paired observations within ±10 and
  ±45 ms, expressed as percentages.
- **Evidence** includes `timeline.jsonl` with one record per captured
  presentation, including its native size and `warmup` or `steady` phase. An
  unreadable frame is steady after the first scored ID or the warmup's end.
  `comparison.mp4` has the sender on the left, receiver
  on the right, receiver sound and a live timing overlay marked
  `WARMUP` or `SCORED`. The replay holds
  the last presented picture across gaps.

## Voice scoring

Late packets count as in A/V. The Voice graders differ from the other rules above since
`schema_version = 6`:

- **Tracking** ([align.py](voice/align.py)) correlates 10 ms steps between 300 Hz and 5 kHz,
  where Opus `voip` keeps the waveform. Each step needs its own playout and a normalized
  correlation of at least 0.5. When a jitter buffer removes a pitch period, the steps
  inside the crossfade count only if the unstamped speech repeats at exactly that lag with
  a correlation above 0.9, the rule NetEq itself uses.
- **Silence** counts only where the unstamped reference speaks, so discontinuous
  transmission in a pause is free. A stall counts against the speech it interrupts.
  `audio_coverage_pct` still covers every step, pauses included, but is not a Clean gate.
- **Downlink ViSQOL** uses Google's 16 kHz speech mode for every row. The 48 kHz audio mode
  scored lossless 24 kHz PCM16 below 32 kbps Opus: about 4.65 without the pilot and 2.5 with
  it, although the replies hold under 0.001% of their energy above 12 kHz.
- **AEC** builds the echo from everything the speaker played, including before the caller
  speaks. The reply must lead the caller by the policy's `far_lead_ms`, within 100 ms, and
  the microphone recording must span every scored step.

## Voice corpus

`grader/stamp --voice` fetches the manifest and audio pinned in [stamp.py](stamp.py). Published
objects never change: a new prompt or manifest gets a new URL, pin and `schema_version`. Since
version 7, `report.json` and `transcript.json` record `corpus_manifest_sha256`. Grading rejects
a fixture stamped from another manifest.
Version 14 changed no score. It dropped the waveform video `comparison.mp4`, which nothing showed, since
`conversation.wav` and `reply.wav` hold the same sound.
Version 13 changed no scoring formula: it decoupled `min_latency_ms` (playout floor) from `max_latency_ms`
(skip ceiling), stopped penalizing `webrtc-chrome-tuned` with a 750 ms floor on Clean/cold-connect, moved
`webrtc-chrome-tuned`, `webrtc-pion-p2p` and WebSocket rows to honest `UNBUDGETED` / `null` skip-cap reporting,
and moved `moq-js-*` agent Opus decoding to live packet arrival.
Version 12 stopped counting a step as lost for a wait under 2 ms inside it, which raises
`speech_coverage_pct` and `audio_coverage_pct` on rows that log when each packet arrived. The browser WebRTC
rows log a device clock, whose recorder already [rounds away](../adapters/chromium/audio.mjs) up to 5 ms.
Version 11 changed no score. The matrix dropped cells that repeat another one, so its
`pareto-*` scenarios no longer include the default budget, `pareto-1500-1500-end` replaces
`blackout-1500-end-tuned`, and the other `-tuned` scenarios are gone.
Version 10 changed no score. `conversation.wav` places what the agent received on the
caller's clock, so waits stay in and late speech sounds late for every stack. `reply.wav` and
`reply-timeline.jsonl` show the agent's reply the same way, counted from its first hand-off. The report
hides the reply's delay in `aec`, so that timeline has a null `latency_ms` there.
Version 9 times every reply at the user's speaker and every turn at the agent's hand-off, as the
[runner](../runner/README.md#voice-timing) describes. `ttfa_ms`, `latency_ms` and `end_of_turn_ms`
from earlier versions are not comparable. In `aec`, `ttfa_ms` and the downlink `latency_ms` are null.
WebSocket and MoQ JS agents no longer hide arrival jitter behind a 20 ms start buffer, which can
lower their uplink `speech_coverage_pct`: by up to 1.2 points for WebSocket on Clean and 0.5 for
MoQ JS. MoQ Native never had one.
Version 8 changed no formula. It marks the shared synthesis schedule and the earlier `tts-blackout-*`
loss described in the [runner](../runner/README.md#voice-ai-epoch-1-harness).

- `word_timestamps_ms` holds one onset per normalized word, from the pinned recognizer's
  token times on the original recordings.
- `caller-turn-02` is the first LibriTTS `test-clean` clip, in path order, that met a
  [filter posted before any recognition](https://github.com/moq-dev/bench/pull/70#issuecomment-8015479536)
  and that `v2-int8` and `v2-fp16` both transcribed perfectly: raw, Clean, 24 kHz PCM16, and
  Opus `audio` and `voip` at 32, 48 and 64 kbps. The previous prompt's "Van" was heard as "Fan".

## Voice calibration

`grader/voice-calibrate` checks the Voice graders without any contender adapter.
Both modes print Markdown tables, write a JSON report under `.tmp/voice-calibrate/`
(override with `--output`) and exit nonzero on failure.

```sh
nix develop --command grader/voice-calibrate --verify
nix develop --command grader/voice-calibrate --compare-checkpoints
```

- `--verify` grades the whole pinned corpus with the active recognizer: Clean twice,
  Opus `audio` at 32, 48 and 64 kbps, Opus `voip` at 24, 32, 48 and 64 kbps, 24 kHz PCM16,
  pilot cancellation, and impairments that must lower the scores. It also requires
  jitter-buffer time stretch to keep its coverage and reply quality, and Opus concealment, repeats, noise,
  silence and splices to fail Clean. `just voice-verify` runs it through `quest test`, and
  the nightly tier runs it when the Voice graders or corpus pins change.
- `--compare-checkpoints` runs each pinned recognizer in processes that receive only
  numbered audio clips, then scores the transcripts. It downloads about 2 GB once.

The PR suite (`nix develop --command just check`) generates its own media
offline and exercises the production scorers. Nix also checks ViSQOL against
Google's 48 kHz guitar/AAC and transcoded speech conformance vectors.
