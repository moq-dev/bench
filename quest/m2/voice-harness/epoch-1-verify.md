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

- Dispatch `bench.yml` with `rehearse` and `voice`, which nothing can publish. Once
  `trim-epoch-1-matrices.md` lands, the 10 adapters × 21 scenarios omit 5 echo cells without a
  browser and 54 budget cells on the 6 unbudgeted rows, leaving 151 cells × 3 seeds = 453
  captures. Nothing has recorded the impaired cells at seeds 2 and 3.
- Confirm that `publish check` accepts it and that the run is sealed and uploaded whole.
- Publish none of it. Its scores must not lead to a change in a gate, profile, formula or
  matrix.
- File upstream issues on `moq-dev/moq` for any genuine MoQ gaps, never hiding
  them by tweaking profiles or adapters.

## Required

- [Trim Epoch 1 A/V workloads and Voice uplink-blackout grid before lock](/quest/m0/trim-epoch-1-matrices.md) - rehearses the trimmed 151-cell (453-capture) Voice matrix
- [Allow bounded, logged capture reruns strictly for ContendedHost voids](/quest/m0/bounded-contention-retries.md) - exercises bounded contention retries on the runner

## Hosts

- linux - end-to-end verification includes Linux `netem`/netns WebSocket TCP contenders

## Related

- [moq-dev/bench#9](https://github.com/moq-dev/bench/issues/9) - parent Voice AI harness and contender matrix issue
- [Publish the first Voice run on bench.moq.dev/voice](/quest/m2/voice-site-and-schedule.md) - unblocked once `voice-epoch-1` verification passes
