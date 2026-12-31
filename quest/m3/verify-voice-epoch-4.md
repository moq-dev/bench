# [S] Finish Voice Epoch 4 cutover hold

## Goal

Finish the two remaining pre-cutover gates for the staged Voice Epoch 4
matrix, then hand the held cutover PR to the maintainer. Keep `active = 3`
until the browser AEC sweep and the reserved nixos rehearsal are both green.
Published Voice Epochs 1 and 3 remain immutable.

## Plan

- Record the completed calibration, compatibility, and gate-tier verification in the cutover PR.
- Keep the cutover PR ready for review with its maintainer hold intact, leave `active = 3`, and do not dispatch `bench.yml` or touch `release/bench` or repository rulesets.

## Waiting

- bench: wait until the exclusive benchmark lock is free and the three-seed browser AEC sweep completes through the unified room. Check: runtime manifests and paired WER, entity, ERLE, and AECMOS evidence exist for all three seeds.
- github: wait until the reserved nixos Epoch 4 rehearsal [run 52909635651](https://github.com/moq-dev/bench/actions/runs/52909635651) at commit `0a3b8df8` finishes. Check: the run is green. Do not cancel or rerun it, and leave the queued AV and Voice rehearsals untouched.
- maintainer: wait until both gates are green and the maintainer approves changing `active = 4`. Check: if either gate fails, the PR stays draft with the evidence recorded in the PR.
- maintainer: wait until the Jan 2 08:00 UTC Voice cron has finished publishing before merging or queueing the cutover PR.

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
