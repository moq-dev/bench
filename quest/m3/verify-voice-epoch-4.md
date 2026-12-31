# [S] Finish Voice Epoch 4 cutover hold

## Goal

Finish the two remaining pre-cutover gates for the staged Voice Epoch 4
matrix, then hand the held cutover PR to the maintainer. Keep `active = 3`
until the browser AEC sweep and the reserved nixos rehearsal are both green.
Published Voice Epochs 1 and 3 remain immutable.

## Completed

- `grader/voice-calibrate --verify --epoch 4` passes, including the 16 kbps
  Opus and telephone-band rejection rows.
- The site and report compatibility tests pass for retained published Epochs 1
  and 3 and the staged Epoch 4 fixtures. A staged epoch remains unpublished.
- Gate-tier verification passes for the changed tree, including live Voice
  adapters and netem paths.

## Remaining gates

- Run the three-seed browser AEC sweep through the unified room after the
  exclusive benchmark lock is free. Preserve the runtime manifests and paired
  WER, entity, ERLE, and AECMOS evidence. The current attempt was blocked by
  the lock and produced no sweep evidence.
- Inspect the reserved nixos Epoch 4 rehearsal
  [run 52909635651](https://github.com/moq-dev/bench/actions/runs/52909635651)
  at commit `0a3b8df8` after it finishes. Do not cancel or rerun it. The queued
  AV and Voice rehearsals remain reserved and must also be left untouched.
- Only when both gates are green may a maintainer change `active = 4`. If a
  gate fails, leave the PR in draft and record the evidence here and in the PR.

## Hold and publication

The cutover PR is prepared for review and remains held. It must not merge or
queue before the Jan 2 08:00 UTC Voice cron has finished publishing. Do not
dispatch `bench.yml`, touch `release/bench`, or change repository rulesets.

## Hosts

- linux - browser AEC sweep with the exclusive benchmark lock
- nix - required staged Voice Epoch 4 rehearsal

## Related

- [moq-dev/bench#250](https://github.com/moq-dev/bench/issues/250) - unified AEC room and calibration
- [moq-dev/bench#248](https://github.com/moq-dev/bench/issues/248) - NAT rebind fairness
- [moq-dev/bench#249](https://github.com/moq-dev/bench/issues/249) - per-seed blackout phase offsets
- [moq-dev/bench#269](https://github.com/moq-dev/bench/issues/269) - reply dropout added-delay metric and start/mid placements
- [moq-dev/bench#312](https://github.com/moq-dev/bench/issues/312) - raise Voice Epoch 4 recovery timeout
- [moq-dev/bench#332](https://github.com/moq-dev/bench/issues/332) - cross-architecture Voice Epoch 4 pilot and ViSQOL calibration
