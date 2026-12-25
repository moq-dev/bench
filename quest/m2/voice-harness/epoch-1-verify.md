# [XS] Rehearse the full voice-epoch-1 matrix on the runner

## Goal

Record one complete `voice-epoch-1` matrix, all three seeds, on the machine that will
record the published run, and package it. This unlocks the `bench.moq.dev/voice` launch
without waiting on `0.23` barge-in or `0.24` Wasm AEC.

## Plan

[moq-dev/bench#138](https://github.com/moq-dev/bench/pull/138) recorded all 249 cells at
seed 1 and Clean at seeds 2 and 3 on a shared host, and no cell failed. The packager
accepted them only with its seed list cut to 1, or its matrix cut to Clean.

What remains is a rehearsal on the `nixos` runner, before the published run:

- Record the full matrix with `python3 -m runner.voice`, unmodified: 747 captures, about
  4 hours with grading on 8 cores. Nothing has recorded the impaired cells at seeds 2 and 3.
- Confirm that the packager accepts it unmodified.
- Publish none of it. Its scores must not lead to a change in a gate, profile, formula or
  matrix.
- File upstream issues on `moq-dev/moq` for any genuine MoQ gaps, never hiding
  them by tweaking profiles or adapters.

## Waiting

- moq-dev/bench: the runner that measures is online. Check: [moq-dev/bench#129](https://github.com/moq-dev/bench/pull/129) is merged.

## Hosts

- linux - end-to-end verification includes Linux `netem`/netns WebSocket TCP contenders

## Required

- [Add p99 latency, post-step recovery metrics, and A/V link-rate series](/quest/m0/p99-recovery-and-link-series.md) - rehearsal must exercise `p99` grading/packaging on the final `voice-epoch-1` schema
- [Surface per-role CPU and RSS metrics from host.jsonl](/quest/m0/per-role-resource-metrics.md) - rehearsal must exercise capture-namespace PID/RSS attribution through the packager
- [Align server uplink ladder demand, CPU-only decode guard, and runtime codec metadata](/quest/m0/bias-server-uplink-and-decode-parity.md) - rehearsal must exercise Voice `opus_mode` validation and packager metadata before `voice-epoch-1` locks
- [Tap MoQ JS A/V directly at canvas/AudioWorklet and tighten SpeakerClock](/quest/m0/bias-moq-js-direct-capture.md) - rehearsal must exercise the tightened `20 ms` `SpeakerClock` on Voice MoQ JS rows
- [Mirror reverse-path impairment, drop uncongested Voice cellular profiles, and count A/V offered bytes](/quest/m0/bias-reverse-netem-and-voice-profiles.md) - rehearsal must exercise bidirectional Voice blackouts and the trimmed 26-scenario matrix
- [Fix Voice null-EoT on dropped endings, in-band WebRTC signaling, and adapter timing/contract parity](/quest/m0/bias-voice-timing-signaling-and-eot.md) - rehearsal must exercise in-band WebRTC signaling, null-EoT/`trailing_lost_ms`, and adapter timing/contract fixes
- [Add zero-human perceptual audio, artifact, and AECMOS-48k graders](/quest/m0/perceptual-audio-and-aecmos-graders.md) - rehearsal must exercise final `voice-epoch-1` schema, ONNX DNSMOS/AECMOS grading, and packaging before publication

## Related

- [moq-dev/bench#9](https://github.com/moq-dev/bench/issues/9) - parent Voice AI harness and contender matrix issue
- [Publish the first Voice run on bench.moq.dev/voice](/quest/m2/voice-site-and-schedule.md) - unblocked once `voice-epoch-1` verification passes
