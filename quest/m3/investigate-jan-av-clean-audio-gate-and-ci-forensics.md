# [S] Investigate Jan 1 A/V Clean audio gate failure and seal CI failure forensics

## Goal

Reproduce and root-cause the January 1 A/V Clean audio gate failure on
`moq-js-direct/bufferbloat/clean/receiver`
([moq-dev/bench#355](https://github.com/moq-dev/bench/issues/355): `@moq/watch`
`skipping missing groups` 600–700 ms jump on `1.opus`, failing the 98%
`audio.audio_coverage_pct` floor), fix or file any upstream `moq-dev/moq` bug
without weakening Clean gates or adding retries (`AGENTS.md` Rules 4 & 8), and
extend `publish/ci/measure` and `.github/workflows/bench.yml` to seal and
upload bounded non-score failure diagnostics whenever a live `measure` run
fails on the wiped runner.

## Plan

Decided 2027-01-01 (maintainer, `/quest-plan` vision backlog audit):

- ✅ Own `Closes #355` and add sealed failure-diagnostics preservation in one
  focused `m3` quest gated behind
  [Verify and cut over to Voice Epoch 4](/quest/m3/verify-voice-epoch-4.md) so
  any new `publish/ci/measure` stage lands after `release/bench` cuts over
  cleanly (`publish/README.md`: adding a stage to `publish/ci/measure` is a
  cutover that requires rehearsing both suites before fast-forwarding
  `release/bench`).
- ✅ Keep failed-run forensics strictly non-score and sealed with
  `BUNDLE_RECIPIENT` under a separate artifact name (`diagnostics`, never
  `run`) so failed captures can never be published by `action=publish` and
  never leak unverified scores publicly (`publish/README.md`).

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
- **Seal non-score failure diagnostics on `measure` failure**:
  - Add a bounded `diagnostics` stage in `publish/ci/measure` (invoked with
    `if: failure() && !cancelled()` in `.github/workflows/bench.yml`'s
    `measure` job) that passes `--keep-failed` or collects only non-score
    diagnostic receipts from any `.failed` / active work directory:
    `host.jsonl`, `impairment.report.json`, `adapter.json`, `profile.toml`,
    `metrics.ndjson`, and supervisor/adapter stderr logs—explicitly **omitting**
    `report.json`, `comparison.mp4`, raw Y4M/WAV media, and `index.json`.
  - Seal the small tarball with `age --recipient "$BUNDLE_RECIPIENT"` and
    upload it as artifact name `diagnostics` (short retention, e.g. 14 days,
    zero secrets on `measure`).
  - Update `site/test/workflow.test.ts` to assert:
    - `measure` remains secret-free,
    - `action=publish` still rejects any artifact whose name is not `run`,
    - `diagnostics` only uploads on failure and never feeds `upload`/`build`/
      `deploy`.
  - Document the `diagnostics` failure artifact in `publish/README.md`.
- Run `just check` and `just ci`.

## Required

- [Verify and cut over to Voice Epoch 4](/quest/m3/verify-voice-epoch-4.md) - avoids introducing a new `publish/ci/measure` stage before PR `#339` cuts over and promotes `release/bench`

## Hosts

- linux - live two-netns `moq-js-direct` reproduction runs on Linux

## Closes

- [moq-dev/bench#355](https://github.com/moq-dev/bench/issues/355) - January A/V run failed the Clean audio gate: moq-js-direct receiver skips missing Opus groups

## Related

- [Harden capture, resume, and publish verification parity and anti-tamper evidence binding](/quest/m3/harden-runner-publish-verification-parity.md) - shares runner evidence verification boundaries
- [Add nightly upstream quick tracking workflow for moq-dev/moq](/quest/m7/nightly-upstream-quick-tracking.md) - catches upstream `moq-js-direct` regressions within 24 h instead of waiting for monthly crons
