# [M] Add nightly upstream quick tracking workflow for moq-dev/moq

## Goal

Add an automated nightly (and `workflow_dispatch`) GitHub Actions workflow
(`.github/workflows/upstream-quick.yml`) that measures upstream `moq-dev/moq`
`main` alongside the pinned `flake.lock` baseline using `just quick --baseline`
on the dedicated Linux benchmark host, computes paired objective and trade-off
deltas without ever touching immutable R2 `runs/` or `release/bench`, and
publishes a compact Markdown/JSON tracking summary so upstream regressions in
`moq`, `web-transport`, and `kodecs` surface within 24 hours (`VISION.md`
Scale Pillar #2).

## Plan

Decided 2027-01-01 (maintainer, `/quest-plan` vision backlog audit):

- ✅ Track upstream `moq-dev/moq` `main` via a dedicated secret-free
  `upstream-quick.yml` workflow running `runner.quick` (seed 1, high-signal
  A/V + Voice cells) completely decoupled from weekly immutable R2
  publications in `bench.yml` (rejected: running full multi-hour matrix sweeps
  nightly; letting upstream runs write to R2 or `release/bench`).
- ✅ Keep the workflow strictly secret-free on the `[self-hosted, public-bench,
  nixos]` runner and schedule it away from the weekly Friday/Saturday cron
  windows (`0 8 * * 5` and `0 8 * * 6`), sharing the `bench` concurrency group
  without `cancel-in-progress` so a nightly run never interrupts a weekly
  `bench.yml` measurement (`publish/README.md` & `site/test/workflow.test.ts`).

Implementation steps:

- **Extend `runner/quick.py` for clean machine-readable comparison & exit
  reporting**:
  - Ensure `python3 -m runner.quick` records the measured `moq` revision (and
    optional `--compare` baseline revision), suite/epoch metadata, and paired
    metric deltas in `quick.json`, plus an optional `--out-md PATH` flag
    rendering a compact paired Markdown table suitable for GitHub Actions job
    summaries (`AGENTS.md` Rules 6–7: never drop coverage/freeze/silence
    companions or invent composite pass/fail scores for subjective trade-offs).
  - Flag only objective completeness regressions (Clean gate failure, frame or
    audio coverage drop, freeze/silence spike, or outage transition) distinctly
    from neutral trade-off shifts (latency, VMAF, ViSQOL, WER), matching
    `publish/diff.py`'s neutrality discipline.
- **Add `.github/workflows/upstream-quick.yml`**:
  - Trigger on Sun–Thu nightly cron (skipping Friday `0 8 * * 5` and Saturday
    `0 8 * * 6` weekly A/V and Voice sweeps) plus `workflow_dispatch` with
    optional `moq_ref` (default `main`) and `suite` (`all|av|voice`).
  - Use `concurrency: { group: bench, cancel-in-progress: false }` so nightly
    runs serialize cleanly with `bench.yml` on the dedicated host without ever
    cancelling an active measurement.
  - Run with zero secrets (`permissions: { contents: read }`) on
    `[self-hosted, public-bench, nixos]`:
    1. Resolve upstream `moq-dev/moq` `moq_ref` to an exact 40-char commit SHA.
    2. Measure the pinned baseline (`just quick --baseline`, caching per
       `bench` + `flake.lock` revision if unchanged or measuring cleanly in the
       same job for apple-to-apple host parity).
    3. Measure upstream `moq` using
       `nix develop --override-input moq github:moq-dev/moq/<sha>` (handling
       upstream `bun.lock` drift cleanly via a temp clone + `bun install` and
       `BENCH_MOQ_MODULES` per `runner/README.md`).
    4. Run `--compare` to produce `quick.json` and `quick.md`, write `quick.md`
       to `$GITHUB_STEP_SUMMARY`, and upload `quick.json` + `quick.md` (no raw
       media) as a workflow artifact.
- **Tests & workflow invariants**:
  - Update `site/test/workflow.test.ts` to allow `schedule` on
    `upstream-quick.yml` alongside `bench.yml` while enforcing that
    `upstream-quick.yml` holds zero secrets, never touches R2 or Cloudflare,
    and never sets `cancel-in-progress: true` on the shared `bench` host
    concurrency group.
  - Add unit tests in `runner/test_runner.py` for `runner/quick.py`'s
    `--out-md` paired output and revision provenance fields.
  - Document the nightly workflow and how to dispatch an ad-hoc upstream SHA
    check in `runner/README.md`.
- Run `just check` and `just ci`.

## Hosts

- linux - live `just quick` verification against a local/upstream `moq` override runs on Linux

## Related

- [Add deterministic git-bisect CLI over just quick for upstream regressions](/quest/m7/upstream-regression-bisection-cli.md) - pairs nightly regression detection with one-command commit bisection
- [Investigate Jan 1 A/V Clean audio gate failure and seal CI failure forensics](/quest/m3/investigate-jan-av-clean-audio-gate-and-ci-forensics.md) - prevents multi-day blind spots between weekly crons
- [Retire adapters/voice-moq-native into stock moq CLI and drop Cargo from flake.nix](/quest/m8/retire-voice-moq-native-crate.md) - once landed, enables `moq-native-*` Voice rows in `--override-input moq` quick runs too
