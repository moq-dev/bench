# m9: CI, caching, and dev-cycle efficiency

## Goal

Cut local pre-push gate CPU burn, host live-slot/RAM contention, and dedicated
`public-bench` CI VM hours without weakening any benchmark integrity gate,
cache-soundness invariant, or workflow security boundary: decouple A/V and
Voice cache scopes, push Nix devShell closures to binary cache, decouple
per-suite release refs, and—conditional on measurements after `m3`'s
root-cause physics speedups land—evaluate remaining `moq-js`/bundle/synthetic
caches and unified scheduled nightly live-matrix tiering.

## Plan

Moved out of `m3` (2027-01-02 maintainer audit) so `m3` stays focused on Voice
Epoch 4 cutover, Epoch 3 pruning, integrity hardening, and `#355` forensics,
while every CI/dev-cycle optimization here stays cleanly tracked and ordered
after Voice Epoch 4 cutover.

Workflow security boundary (`site/test/workflow.test.ts`, decided 2027-01-02
by maintainer):
- Allow a `push`-to-`main` (path-filtered) trigger **strictly** for the
  secret-isolated `.github/workflows/nix-cache.yml` build/push workflow,
  enforced explicitly in `site/test/workflow.test.ts`.
- Unify scheduled nightly execution with
  [m7](/quest/m7/nightly-upstream-quick-tracking.md): run both scheduled
  nightly `quest test --tier nightly --all` sweeps and Sun–Thu upstream
  `runner.quick` tracking under one coordinated `bench.yml` Sun–Thu nightly
  schedule and `concurrency: { group: bench, cancel-in-progress: false,
  queue: max }` contract (zero extra `schedule` workflows and zero widening of
  the `public-bench` runner group).
