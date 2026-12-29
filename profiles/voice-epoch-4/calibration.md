# Epoch 4 AEC calibration evidence

These are single-seed (`seed = 1`) staged diagnostic captures from the same `aec`
profile, with `far_lead_ms = 1500` and `enr_db = -6`. They are calibration
evidence, not published cell scores. Each completed capture passed the runner's
veth, kernel-netem, adapter, and evidence checks. The complete settings below are
the runtime `MediaStreamTrack.getSettings()` values from each browser row. The
AEC columns are the published double-talk measurements from the same capture.

| Row | WER | entity accuracy | ERLE (dB) | double-talk WER | AECMOS echo | AECMOS degradation | AEC mode | echo cancellation | noise suppression | AGC | sample rate | channels |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | --- | --- | --- | --- | ---: | ---: |
| Chrome default | 29.4% | 88.9% | 31.9 | 33.3% | 4.40 | 1.52 | libwebrtc AEC3 | true | true | true | 48,000 | 1 |
| Chrome tuned | 5.9% | 100% | 21.4 | 0.0% | 4.52 | 1.86 | libwebrtc AEC3 | true | false | false | 48,000 | 1 |
| LiveKit SFU | 41.2% | 88.9% | 34.8 | 40.0% | 4.63 | 1.52 | browser default | true | true | true | 48,000 | 1 |
| MoQ JS baseline | 88.2% | 55.6% | 1.3 | 53.3% | 4.28 | 3.55 | off | false | false | false | 44,100 | 2 |

The retained MoQ score was captured before the exact 48 kHz mono room
constraint landed. The Epoch 4 live test now verifies that the room track
reports 48 kHz mono, and the score will be refreshed in the publication sweep.

For comparison, the valid four-row old-point capture in issue #250 was:

| Point (`far_lead_ms`, `enr_db`) | Chrome default | Chrome tuned | LiveKit SFU | MoQ JS baseline |
| --- | ---: | ---: | ---: | ---: |
| `(1000, 0)` historical Epoch 1 | 67% WER | 60% WER | 107% WER | 113% WER |
| `(1500, -6)` staged Epoch 4 | 29.4% WER | 5.9% WER | 41.2% WER | 88.2% WER |

The historical Epoch 1 diagnostic at the old point is the four-row sweep point
from issue #250. The current point shows the three browser AEC rows retaining
substantially more echo rejection than the uncancelled baseline. It does not
rank the browser implementations because the retained rows have one seed and
the MoQ score predates the final exact room-format constraint. A post-fix MoQ
capture and a four-row, three-seed publication are still required before Epoch
4 is cut over.

Compared with that old point, the staged calibration lowered LiveKit's WER from
107% to 41.2% and raised entity accuracy from 0% to 88.9% while retaining a live
browser-default AEC3 path. Chrome default and LiveKit report all three browser
processing flags enabled. Chrome tuned reports only `echoCancellation: true`,
as requested by that row. All three current browser rows report 48 kHz mono.
Their room timelines date the interruption from the first audible sample, while
the LiveKit hand-off is recorded separately. The hand-off and room onset stay
ordered, and the locked 1,500 ms lead is observed. These measurements rule out a
hidden capture setting or a room-clock offset, but they do not identify whether
the improvement came from the lead, the quieter echo, or their interaction,
because both profile parameters changed together. The LiveKit-specific cause is
therefore undetermined pending the two single-factor control points and the
three-seed sweep. Epoch 3 remains unchanged.
