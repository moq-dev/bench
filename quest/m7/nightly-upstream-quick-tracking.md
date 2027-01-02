# [M] Add nightly upstream quick tracking for moq-dev/moq

## Goal

Add automated Sun–Thu nightly (and `workflow_dispatch`) upstream tracking
inside `.github/workflows/bench.yml` (`action=quick`) that measures upstream
`moq-dev/moq` `main` alongside the pinned `flake.lock` baseline using
`runner.quick` (covering `moq-native-direct`, `moq-js-direct`, and Chrome
baselines across both A/V and Voice) on the dedicated Linux benchmark host,
records paired objective and trade-off deltas—including Clean-gate failures—in
`quick.json` and `quick.md` without ever touching immutable R2 `runs/`,
`release/bench`, or any secrets, and surfaces upstream regressions within 24
hours (`VISION.md` Scale Pillar #2).

## Plan

Decided 2027-01-01 (maintainer, `/quest-plan` vision backlog audit; refined
after round-1 review):

- ✅ Run nightly upstream tracking as a dedicated secret-free `quick` job
  inside `.github/workflows/bench.yml` (rather than a separate workflow file)
  so the `moq-dev` org's `public-bench` runner group stays restricted
  exclusively to `bench.yml` on `main` (`publish/README.md:237`) with zero
  trust-boundary widening and inherits `bench.yml`'s exact
  `concurrency: { group: bench, cancel-in-progress: false, queue: max }`
  queueing guarantee so a nightly run can never displace a pending weekly sweep
  or release rehearsal (rejected: adding a second workflow that cannot acquire
  the `public-bench` runner without widening org runner-group permissions;
  omitting `queue: max`).
- ✅ Coordinate scheduled nightly execution with
  [Move heavy multi-scenario live netem matrices to async nightly and release-gate tiers](/quest/m9/tier-heavy-live-matrices-and-calibration-async.md)
  (decided 2027-01-02 by maintainer): keep one unified Sun–Thu `0 8 * * 0-4`
  nightly schedule inside `.github/workflows/bench.yml` (inheriting
  `concurrency: { group: bench, cancel-in-progress: false, queue: max }` and
  zero runner-group widening), where this quest adds the secret-free `quick`
  job and `m9`'s `tier-heavy-live-matrices` adds the companion secret-free
  `nightly-tests` (`quest test --tier nightly --all`) job on that same Sun–Thu
  schedule rather than creating a competing second scheduled workflow.
- ✅ Update `site/test/workflow.test.ts` (`lines 69-85`, `212`) explicitly so
  only Friday (`0 8 * * 5`) and Saturday (`0 8 * * 6`) schedules can trigger
  `measure` + `upload` publication, while Sun–Thu (`0 8 * * 0-4`) triggers
  secret-free nightly jobs only.

- ✅ Explicitly run `--adapter moq-native-direct --adapter moq-js-direct
  --baseline` for A/V (in addition to `moq-js-direct --baseline` for Voice) so
  Chromium A/V receiver regressions like `#355` (`moq-js-direct/bufferbloat/clean/receiver`)
  are caught nightly rather than missed by `runner/quick.py`'s native-only A/V
  default.

Implementation steps:

- **Extend `runner/quick.py` for resilient machine-readable reporting**:
  - Record the measured `moq` revision (and optional `--compare` baseline
    revision), suite/epoch metadata, per-suite status, and paired metric deltas
    in `quick.json`, plus `--out-md PATH` rendering a compact paired Markdown
    table suitable for `$GITHUB_STEP_SUMMARY` (`AGENTS.md` Rules 6–7: never
    drop coverage/freeze/silence companions or invent composite pass/fail
    scores for subjective trade-offs).
  - Add resilient failure reporting (e.g. `--continue-on-error` or structured
    failure capture inside `run_quick`): if an A/V or Voice Clean gate or cell
    fails, record the failed suite/cell error in `quick.json` and `quick.md`,
    still execute the other suite so both directions report cleanly, write
    both artifacts, and **then** exit nonzero.
  - Flag only objective completeness regressions (Clean gate failure, frame or
    audio coverage drop, freeze/silence spike, or outage transition) distinctly
    from neutral trade-off shifts (latency, VMAF, ViSQOL, WER), matching
    `publish/diff.py`'s neutrality discipline.
- **Add secret-free `quick` action and Sun–Thu schedule in
  `.github/workflows/bench.yml`**:
  - Add `quick` to `workflow_dispatch.inputs.action` (plus optional `moq_ref`,
    default `main`) and add a Sun–Thu nightly cron (e.g. `0 8 * * 0-4`, clear
    of the weekly Friday `0 8 * * 5` A/V and Saturday `0 8 * * 6` Voice crons)
    while keeping `concurrency: { group: bench, cancel-in-progress: false,
    queue: max }` unchanged.
  - Keep `measure`, `upload`, `build`, and `deploy` strictly skipped when
    `action == 'quick'` or on the Sun–Thu cron so nightly tracking never writes
    to R2, never touches `release/bench`, and never invokes any job with
    secrets.
  - Add a dedicated secret-free `quick` job (`runs-on: [self-hosted,
    public-bench, nixos]`, `permissions: { contents: read }`) that:
    1. Resolves upstream `moq-dev/moq` `moq_ref` to an exact 40-char commit
       SHA.
    2. Measures the pinned baseline on both suites with explicit A/V browser
       coverage (`--suite av --adapter moq-native-direct --adapter moq-js-direct --baseline`
       and `--suite voice --baseline`).
    3. Measures upstream `moq` via
       `nix develop --override-input moq github:moq-dev/moq/<sha>` (handling
       upstream `bun.lock` drift cleanly via a temp clone + `bun install` and
       `BENCH_MOQ_MODULES` per `runner/README.md`) with the exact same adapter
       selections, verifying `moq-js-direct` `clean/receiver` appears in the
       paired output.
    4. Runs `--compare` + `--out-md`, writes `quick.md` to
       `$GITHUB_STEP_SUMMARY`, and uploads `quick.json` + `quick.md` (no raw
       media, artifact name `quick-report`, never `run`) as a workflow
       artifact.
- **Tests & workflow invariants**:
  - Update `site/test/workflow.test.ts` to assert:
    - `bench.yml` keeps `concurrency: { group: bench, cancel-in-progress: false, queue: max }`,
    - the `quick` job holds zero secrets, never feeds `upload`/`build`/
      `deploy`, and never uploads an artifact named `run`,
    - only Friday (`0 8 * * 5`) and Saturday (`0 8 * * 6`) schedules trigger
      `measure` + `upload` publication, while Sun–Thu (`0 8 * * 0-4`) triggers
      only secret-free nightly jobs (`quick`, and `nightly-tests` once `m9`
      adds it) and never `measure` or `upload`.
  - Add unit tests in `runner/test_runner.py` for `runner/quick.py`'s
    `--out-md` paired output, revision provenance, `moq-js-direct` A/V
    selection, and resilient reporting when one suite fails a Clean gate.
  - Document `action=quick` and the Sun–Thu schedule in `runner/README.md` and
    `publish/README.md`.
- Run `just check` and `just ci`.

## Hosts

- linux - live `just quick` verification against a local/upstream `moq` override runs on Linux

## Required

- [Verify and cut over to Voice Epoch 4](/quest/m3/verify-voice-epoch-4.md) - freezes `.github/workflows/bench.yml`, `runner/quick.py`, and `site/test/workflow.test.ts` until the rehearsed Epoch 4 cutover completes

## Related

- [Move heavy multi-scenario live netem matrices to async nightly and release-gate tiers](/quest/m9/tier-heavy-live-matrices-and-calibration-async.md) - shares the Sun–Thu `0 8 * * 0-4` secret-free nightly schedule in `bench.yml`
- [Add deterministic git-bisect CLI over runner cells for upstream MoQ regressions](/quest/m7/upstream-regression-bisection-cli.md) - pairs nightly regression detection with one-command commit bisection
- [Investigate and fix Jan 1 A/V Clean audio gate failure (#355)](/quest/m3/investigate-jan-av-clean-audio-gate.md) - catches `moq-js-direct` A/V receiver Clean-gate regressions within 24 h
- [Retire adapters/voice-moq-native into stock moq CLI and drop Cargo from flake.nix](/quest/m8/retire-voice-moq-native-crate.md) - once landed, enables `moq-native-*` Voice rows in `--override-input moq` quick runs too
