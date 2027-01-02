# m3: Voice Epoch 4 cutover, integrity hardening, and Clean-gate forensics

## Goal

Cut Voice over cleanly to Epoch 4, prune temporary Epoch 3 adapter compat
branches, harden A/V and Voice adapter integrity lints, runner/publisher
verification parity, published schema locks, and CI caches, and resolve the
Jan 1 A/V Clean audio gate failure (`#355`) plus sealed failure diagnostics—
without breaking published Epoch 1 schemas or weakening any `AGENTS.md`
Anti-Tamper rule.

## Plan

Every quest in `m3` preserves published epoch-1 evidence schemas and keeps
genuinely useful test, calibration, visual, and local-preview capabilities
intact while deleting real duplication and closing verified integrity and
correctness gaps. Upstream-blocked `moq` `0.23.x` Rule 8 retirements live in
[m8](/quest/m8/README.md) and broader CI/dev-cycle cost optimizations live in
[m9](/quest/m9/README.md) so `m3` completes cleanly once local stabilization
and Voice Epoch 4 cutover finish.
