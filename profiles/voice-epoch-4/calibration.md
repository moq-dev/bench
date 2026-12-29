# Epoch 4 AEC calibration evidence

These are single-seed (`seed = 1`) staged diagnostic captures from the same `aec`
profile, with `far_lead_ms = 1500` and `enr_db = -6`. They are calibration
evidence, not published cell scores. Each completed capture passed the runner's
veth, kernel-netem, adapter, and evidence checks. The complete settings below are
the runtime `MediaStreamTrack.getSettings()` values from each browser row.

| Row | WER | entity accuracy | ERLE (dB) | AEC mode | echo cancellation | noise suppression | AGC | sample rate | channels |
| --- | ---: | ---: | ---: | --- | --- | --- | --- | ---: | ---: |
| Chrome default | 29.4% | 88.9% | 31.9 | libwebrtc AEC3 | true | true | true | 48,000 | 1 |
| LiveKit SFU | 41.2% | 88.9% | 34.8 | browser default | true | true | true | 48,000 | 1 |
| MoQ JS baseline | 88.2% | 55.6% | 1.3 | off | false | false | false | 44,100 | 2 |

For comparison, the valid four-row old-point capture in issue #250 was:

| Point (`far_lead_ms`, `enr_db`) | Chrome default | Chrome tuned | LiveKit SFU | MoQ JS baseline |
| --- | ---: | ---: | ---: | ---: |
| `(1000, 0)` historical Epoch 1 | 67% WER | 60% WER | 107% WER | 113% WER |
| `(1500, -6)` staged Epoch 4 | 29.4% WER | pending uncontended capture | 41.2% WER | 88.2% WER |

The historical Epoch 1 diagnostic at the old point is the four-row sweep point
from issue #250. The current point shows the intended separation between the
browser AEC paths and the uncancelled baseline. A valid current-point Chrome
tuned row and a four-row, three-seed publication are still required before Epoch
4 is cut over. The missing current tuned row is not used to claim a ranking.

Compared with that old point, the staged calibration lowered LiveKit's WER from
107% to 41.2% and raised entity accuracy from 0% to 88.9% while retaining a live
browser-default AEC3 path. This is a measured calibration change, not a diagnosis
of why LiveKit and Chrome differed at the old point. Completing that causal
diagnosis remains a required pre-cutover step in `quest/m3/verify-voice-epoch-4.md`.
Epoch 3 remains unchanged.
