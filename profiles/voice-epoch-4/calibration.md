# Epoch 4 AEC calibration evidence

The retained four-row table below is a single-seed (`seed = 1`) Epoch 4
diagnostic capture from the same `aec` profile, with `far_lead_ms = 1500` and
`enr_db = -6`. It is calibration evidence, not a published cell score. Each
completed capture passed the runner's veth, kernel-netem, adapter, and evidence
checks. The complete settings below are
the runtime `MediaStreamTrack.getSettings()` values from each browser row. The
AEC columns are the published double-talk measurements from the same capture.

| Row | WER | entity accuracy | ERLE (dB) | double-talk WER | AECMOS echo | AECMOS degradation | AEC mode | echo cancellation | noise suppression | AGC | voice isolation | sample rate | channels |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | --- | --- | --- | --- | --- | ---: | ---: |
| Chrome default | 23.5% | 100% | 31.9 | 26.7% | 4.30 | 1.41 | libwebrtc AEC3 | true | true | true | false | 48,000 | 1 |
| Chrome tuned | 17.6% | 100% | 21.1 | 13.3% | 4.48 | 1.92 | libwebrtc AEC3 | true | false | false | false | 48,000 | 1 |
| LiveKit SFU | 17.6% | 100% | 35.3 | 20.0% | 4.62 | 1.62 | browser default | true | true | true | false | 48,000 | 1 |
| MoQ JS baseline | 35.3% | 100% | 1.2 | 13.3% | 3.80 | 3.42 | off | false | false | false | false | 44,100 | 2 |

The rows above are retained live Linux captures at the Epoch 4 point. Epoch 4
requests the room's 48 kHz mono format for every browser microphone. The retained
MoQ JS device still reports its native 44.1 kHz stereo settings, which remain the
source of truth in `adapter.json`; `Publish.Audio.Capture` performs the shared
boundary normalization. The complete runtime settings remain visible, including
`voiceIsolation`, rather than being inferred from the room configuration.

For comparison, the valid four-row old-point capture in issue #250 was:

| Point (`far_lead_ms`, `enr_db`) | Chrome default | Chrome tuned | LiveKit SFU | MoQ JS baseline |
| --- | ---: | ---: | ---: | ---: |
| `(1000, 0)` historical Epoch 1 | 67% WER | 60% WER | 107% WER | 113% WER |
| `(1500, -6)` Epoch 4 | 23.5% WER | 17.6% WER | 17.6% WER | 35.3% WER |

The historical Epoch 1 diagnostic at the old point is the four-row sweep point
from issue #250. The current point shows the three browser AEC rows retaining
substantially more echo rejection than the uncancelled baseline. It does not
rank the browser implementations because these are one-seed diagnostics. The
three-seed sweep below supplies the cutover evidence.

The retained table must not be read as proof that WER or entity accuracy
separates the uncancelled row. Fresh Epoch 4 diagnostics found the
following for MoQ JS direct. All three deterministic seeds exceed the Epoch 4
20% Clean reference WER threshold, while entity accuracy alone is not a stable
discriminator. These are AEC diagnostics, so the Clean threshold is descriptive
here rather than a publication gate.

| MoQ JS direct seed | WER | entity accuracy | double-talk WER | ERLE (dB) | result |
| ---: | ---: | ---: | ---: | ---: | --- |
| 1 | 94.1% | 55.6% | 60.0% | 1.27 | valid, above Clean WER reference |
| 2 | 47.1% | 100% | 20.0% | 1.33 | valid, above Clean WER reference |
| 3 | 88.2% | 55.6% | 53.3% | 1.30 | valid, above Clean WER reference |

The two single-factor LiveKit controls identify the primary cause of the old
107% WER result. They use the same Epoch 4 profile and one deterministic seed,
changing only the named parameter.

| LiveKit control | `far_lead_ms` | `enr_db` | WER | entity accuracy | double-talk WER | ERLE (dB) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Epoch 4 point | 1500 | -6 | 11.8% | 88.9% | 13.3% | 32.7 |
| ENR-only control | 1500 | 0 | 94.1% | 0% | 93.3% | 24.1 |
| lead-only control | 1000 | -6 | 35.3% | 88.9% | 33.3% | 35.9 |

Holding the lead at 1,500 ms and raising ENR from -6 dB to 0 dB reproduces a
near-total LiveKit failure. Holding ENR at -6 dB and shortening the lead to
1,000 ms produces a worse WER than the Epoch 4 point in this control, without
reproducing the 0% entity result. The ENR control is the strong causal signal
for the #250 failure. The single lead control is consistent with a secondary
effect, but its one-seed WER is within the spread of the retained Epoch 4
captures, so it is not treated as independently established. The Epoch 4 point
keeps the lower ENR and the longer lead. MoQ JS WER exceeds the 20% Clean
reference in all three seeds, while Chrome default also exceeds that reference
in the retained single-seed table. The entity column still needs a three-seed browser
publication sweep before it can be used to rank the rows.

## Three-seed browser AEC sweep

These 15 captures are the live Epoch 4 `aec` sweep on `azure-arm` (aarch64),
three deterministic seeds per browser row. Every bundle passed the runner's
contention, veth, kernel-netem, adapter, and evidence checks. The coverage columns
are paired with the conditional scores as required by the benchmark contract.

| Adapter | Seed | ERLE dB | `uplink.wer` | `aec.double_talk_wer` | Entity accuracy % | AECMOS echo | AECMOS degradation | Uplink speech coverage % | Double-talk speech coverage % |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| moq-js-direct | 1 | 1.3 | 0.647 | 0.400 | 88.9 | 4.19 | 3.27 | 77.4 | 100.0 |
| moq-js-direct | 2 | 1.3 | 0.882 | 0.600 | 55.6 | 4.02 | 3.22 | 78.8 | 100.0 |
| moq-js-direct | 3 | 1.2 | 0.941 | 0.600 | 55.6 | 4.02 | 2.99 | 77.6 | 100.0 |
| moq-js-relay | 1 | 1.4 | 0.412 | 0.133 | 100.0 | 4.33 | 3.33 | 78.3 | 100.0 |
| moq-js-relay | 2 | 1.2 | 0.941 | 0.600 | 55.6 | 4.38 | 3.47 | 77.1 | 100.0 |
| moq-js-relay | 3 | 1.2 | 0.882 | 0.267 | 88.9 | 4.21 | 3.31 | 78.0 | 100.0 |
| webrtc-chrome-default | 1 | 30.2 | 0.353 | 0.400 | 88.9 | 4.43 | 1.53 | 41.8 | 78.5 |
| webrtc-chrome-default | 2 | 30.1 | 0.235 | 0.267 | 88.9 | 4.40 | 1.33 | 35.5 | 70.8 |
| webrtc-chrome-default | 3 | 22.7 | 0.059 | 0.067 | 88.9 | 4.46 | 1.44 | 37.9 | 75.6 |
| webrtc-chrome-tuned | 1 | 21.8 | 0.176 | 0.200 | 88.9 | 4.41 | 1.40 | 37.9 | 69.9 |
| webrtc-chrome-tuned | 2 | 20.5 | 0.294 | 0.333 | 88.9 | 4.68 | 1.62 | 42.8 | 71.1 |
| webrtc-chrome-tuned | 3 | 20.1 | 0.235 | 0.267 | 100.0 | 4.34 | 1.67 | 45.5 | 78.5 |
| webrtc-livekit-sfu | 1 | 32.2 | 0.294 | 0.333 | 100.0 | 4.84 | 1.80 | 29.2 | 61.2 |
| webrtc-livekit-sfu | 2 | 34.8 | 0.412 | 0.400 | 77.8 | 4.55 | 1.39 | 30.1 | 60.3 |
| webrtc-livekit-sfu | 3 | 32.6 | 0.294 | 0.333 | 77.8 | 4.57 | 1.73 | 31.5 | 67.0 |

`capture_settings.echoCancellation` is false on both MoQ JS rows and true on
all three browser canceller rows. The lowest canceller ERLE is 20.1 dB while
uncancelled rows are at most 1.4 dB. Canceller `uplink.wer` reaches at most 0.412,
and every canceller is below both uncancelled rows for each seed. The tightest
seed-1 comparison is 0.353 versus 0.412. These are neutral measurements and do
not rank transports.

The WER gate uses `uplink.wer`, whose 94.1% control is the WER column in the
calibration table above. It does not use the double-talk column. Plainly,
`aec.double_talk_wer` does not separate the rows in every seed. In seed 1,
moq-js-relay is 0.133 while the browser cancellers are 0.200 to 0.400.

The Epoch 4 verifier (`grader/voice-calibrate --verify --epoch 4`) passes its
full corpus and both uncancelled-echo controls. The ordinary 0 dB pair checks
ERLE, false-barge rate, double-talk WER, and entity accuracy. The lower-ENR
earlier-reply pair checks ERLE and false-barge rate, the two metrics that move
in that construction.

Compared with that old point, the Epoch 4 calibration's retained capture lowered
LiveKit's WER from 107% to 17.6% and raised entity accuracy from 0% to 100%
while retaining a live browser-default AEC3 path. The fresh control table above
is the causal evidence for the parameter change. Chrome default and LiveKit report all three browser
processing flags enabled. Chrome tuned reports only `echoCancellation: true`,
as requested by that row. Chrome and LiveKit report 48 kHz mono. MoQ JS retains
Chromium's 44.1 kHz stereo device settings in its manifest before the shared
capture boundary normalizes the room audio.
Their room timelines date the interruption from the first audible sample, while
the LiveKit hand-off is recorded separately. The hand-off and room onset stay
ordered, and the locked 1,500 ms lead is observed. These measurements rule out a
hidden capture setting or a room-clock offset. The two single-factor controls
establish the louder echo as the primary LiveKit failure mode. Epoch 3 remains
unchanged.
