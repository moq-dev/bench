# Epoch 4 AEC calibration evidence

These are single-seed (`seed = 1`) staged diagnostic captures from the same `aec`
profile, with `far_lead_ms = 1500` and `enr_db = -6`. They are calibration
evidence, not published cell scores. Each completed capture passed the runner's
veth, kernel-netem, adapter, and evidence checks. The complete settings below are
the runtime `MediaStreamTrack.getSettings()` values from each browser row. The
AEC columns are the published double-talk measurements from the same capture.

| Row | WER | entity accuracy | ERLE (dB) | double-talk WER | AECMOS echo | AECMOS degradation | AEC mode | echo cancellation | noise suppression | AGC | sample rate | channels |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | --- | --- | --- | --- | ---: | ---: |
| Chrome default | 23.5% | 100% | 31.9 | 26.7% | 4.30 | 1.41 | libwebrtc AEC3 | true | true | true | 48,000 | 1 |
| Chrome tuned | 17.6% | 100% | 21.1 | 13.3% | 4.48 | 1.92 | libwebrtc AEC3 | true | false | false | 48,000 | 1 |
| LiveKit SFU | 17.6% | 100% | 35.3 | 20.0% | 4.62 | 1.62 | browser default | true | true | true | 48,000 | 1 |
| MoQ JS baseline | 35.3% | 100% | 1.2 | 13.3% | 3.80 | 3.42 | off | false | false | false | 44,100 | 2 |

The rows above are retained live Linux captures at the staged point. Chromium's
uncancelled MoQ JS track reports its native PulseAudio stream as 44.1 kHz stereo
even though `room.py` paces a 48 kHz mono pipe. `Publish.Audio.Capture` performs
the Voice boundary downmix and resample, and the complete native settings remain
in `adapter.json`. The live test checks those settings and the three disabled
processing flags rather than replacing them with the room's pipe format.

For comparison, the valid four-row old-point capture in issue #250 was:

| Point (`far_lead_ms`, `enr_db`) | Chrome default | Chrome tuned | LiveKit SFU | MoQ JS baseline |
| --- | ---: | ---: | ---: | ---: |
| `(1000, 0)` historical Epoch 1 | 67% WER | 60% WER | 107% WER | 113% WER |
| `(1500, -6)` staged Epoch 4 | 23.5% WER | 17.6% WER | 17.6% WER | 35.3% WER |

The historical Epoch 1 diagnostic at the old point is the four-row sweep point
from issue #250. The current point shows the three browser AEC rows retaining
substantially more echo rejection than the uncancelled baseline. It does not
rank the browser implementations because these are one-seed diagnostics. A
four-row, three-seed publication is still required before Epoch 4 is cut over.

Compared with that old point, the staged calibration lowered LiveKit's WER from
107% to 17.6% and raised entity accuracy from 0% to 100% while retaining a live
browser-default AEC3 path. Chrome default and LiveKit report all three browser
processing flags enabled. Chrome tuned reports only `echoCancellation: true`,
as requested by that row. Chrome and LiveKit report 48 kHz mono. MoQ JS retains
Chromium's 44.1 kHz stereo device settings in its manifest before the shared
capture boundary normalizes the room audio.
Their room timelines date the interruption from the first audible sample, while
the LiveKit hand-off is recorded separately. The hand-off and room onset stay
ordered, and the locked 1,500 ms lead is observed. These measurements rule out a
hidden capture setting or a room-clock offset, but they do not identify whether
the improvement came from the lead, the quieter echo, or their interaction,
because both profile parameters changed together. The LiveKit-specific cause is
therefore undetermined pending the two single-factor control points and the
three-seed sweep. Epoch 3 remains unchanged.
