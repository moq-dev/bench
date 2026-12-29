# Epoch 4 AEC calibration evidence

These are single-seed (`seed = 1`) staged diagnostic captures from the same `aec`
profile, with `far_lead_ms = 1500` and `enr_db = -6`. They are calibration
evidence, not published cell scores. Each capture passed the runner's veth,
kernel-netem, adapter, and evidence checks. The complete settings below are the
runtime `MediaStreamTrack.getSettings()` values from each browser row.

| Row | WER | entity accuracy | ERLE (dB) | AEC mode | echo cancellation | noise suppression | AGC | sample rate | channels |
| --- | ---: | ---: | ---: | --- | --- | --- | --- | ---: | ---: |
| Chrome default | 29.4% | 88.9% | 31.9 | libwebrtc AEC3 | true | true | true | 48,000 | 1 |
| LiveKit SFU | 41.2% | 88.9% | 34.8 | browser default | true | true | true | 48,000 | 1 |
| MoQ JS baseline | 88.2% | 55.6% | 1.3 | off | false | false | false | 44,100 | 2 |

The Chrome tuned capture was voided by the runner's host-contended benchmark
gate and is intentionally absent from this table. It was not used to choose the
locked parameters. The three completed rows show the intended separation between
the two browser AEC paths and the uncancelled baseline. A four-row, three-seed
publication remains a later epoch cutover task.

The historical issue-250 result used `enr_db = 0` and `far_lead_ms = 1000`.
Compared with that result, the staged calibration lowered LiveKit's WER from
107% to 41.2% and raised key-entity accuracy from 0% to 88.9% while retaining a
live browser-default AEC3 path. This is why the Epoch 4 values are locked for
the pilot rather than retroactively changing Epoch 3.
