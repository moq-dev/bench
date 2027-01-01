# [S] Investigate and fix Jan 1 A/V Clean audio gate failure (#355)

## Goal

Reproduce and root-cause the January 1 A/V Clean audio gate failure on
`moq-js-direct/bufferbloat/clean/receiver`
([moq-dev/bench#355](https://github.com/moq-dev/bench/issues/355): `@moq/watch`
`skipping missing groups` 600–700 ms jump on `1.opus`, failing the 98%
`audio.audio_coverage_pct` floor), and fix or file/pin the upstream
`moq-dev/moq` root cause without weakening Clean gates or adding capture
retries (`AGENTS.md` Rules 4 & 8).

## Plan

Decided 2027-01-01 (maintainer, `/quest-plan` vision backlog audit; split after
round-1 review):

- ✅ Split `#355` root-cause investigation from
  [Seal non-score failure diagnostics on full CI measure failures](/quest/m3/seal-ci-failure-diagnostics.md)
  so reproducing and fixing a live Clean-gate failure is never deadlocked
  behind [Verify and cut over to Voice Epoch 4](/quest/m3/verify-voice-epoch-4.md)
  (whose own default A/V rehearsal runs `moq-js-direct/bufferbloat/clean/receiver`
  before `release/bench` can advance).

Implementation steps:

- **Reproduce and isolate `#355` on Linux**:
  - Run repeated captures on an idle Linux host at the measured revision
    (`ca4b1d7eafc986e5b1ac1f801701d5adc47f929d`) and current `main` with
    `python3 -m runner .tmp/repro-355 --adapter moq-js-direct --scenario clean --mode receiver --keep-failed`.
  - Inspect `work/evidence/` (`host.jsonl`, `impairment.report.json`,
    publisher `metrics.ndjson`, `@moq/watch` console logs, `adapter.json`) to
    separate publisher pacing/group-key stalls, `@moq/watch` skip logic,
    Chromium scheduling stalls, and host pauses.
  - If the bug is in `moq-dev/moq` (server publisher or `@moq/watch`), file a
    reproducible upstream issue with full evidence (referencing `#14810` /
    `#14852`) and bump `flake.lock` once fixed—never relax Clean gates or add
    capture retries in `runner/` (`AGENTS.md` Rules 4 & 8). If the bug is in
    `adapters/moq-js-direct/` or `adapters/chromium/`, fix the root cause here
    with a regression test.
- Run `just check` and `just ci`.

## Hosts

- linux - live two-netns `moq-js-direct` reproduction runs on Linux

## Closes

- [moq-dev/bench#355](https://github.com/moq-dev/bench/issues/355) - January A/V run failed the Clean audio gate: moq-js-direct receiver skips missing Opus groups

## Related

- [Seal non-score failure diagnostics on full CI measure failures](/quest/m3/seal-ci-failure-diagnostics.md) - preserves bounded non-score receipts if a future CI run fails on the wiped runner
- [Add nightly upstream quick tracking for moq-dev/moq](/quest/m7/nightly-upstream-quick-tracking.md) - catches upstream `moq-js-direct` A/V receiver regressions within 24 h instead of waiting for weekly crons
