# m9: Dedicated CI VM and release-rehearsal efficiency

## Goal

Cut dedicated `public-bench` CI VM hours without weakening any benchmark
integrity gate or workflow security boundary: push Nix devShell closures to
binary cache (eliminating 16-minute cold Rust/JS rebuilds on every wiped VM)
and decouple per-suite release refs / routine non-cutover rehearsals.

## Plan

Merge-gate speedups (`just ci` diff-scoping, A/V↔Voice cache decoupling, fast
PR suites, and async `nightly` / `release-gate` tiering) moved into
[m3](/quest/m3/README.md) under Vision update `kixel-ai/quest#3220` (2027-01-02)
so every upcoming `m4`–`m8` PR gets `< 10 m` merges right after Voice Epoch 4
cutover, while speculative disk-cache quests superseded by `m3` physics speedups
were dropped. Dedicated `public-bench` CI VM optimizations stay cleanly tracked
here.

Workflow security boundary (`site/test/workflow.test.ts`, decided 2027-01-02
by maintainer):
- Allow a `push`-to-`main` (path-filtered) trigger **strictly** for the
  secret-isolated `.github/workflows/nix-cache.yml` build/push workflow,
  enforced explicitly in `site/test/workflow.test.ts`.
