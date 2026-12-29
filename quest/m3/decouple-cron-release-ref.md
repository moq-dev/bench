# [S] Publish scheduled runs from a fast-forwarded release/bench ref

## Goal

Decouple `.github/workflows/bench.yml`'s scheduled and default `run`
publications from raw `main` by checking out and measuring a fast-forwarded
`release/bench` branch (while `rehearse` continues testing `main`), protecting
the indefinitely locked R2 `runs/` prefix from unverified commits on `main` and
eliminating the need to carry temporary dual-epoch compatibility branches in
adapters on `main`.

## Plan

Decided 2026-12-29 (maintainer, `/quest-plan`):

- ✅ Publish scheduled crons (and default `action: run` dispatches) from a
  fast-forwarded `release/bench` ref updated only after green `just ci` +
  rehearsal, rather than measuring raw `main` straight into immutable R2
  (rejected: stage cron runs to a mutable `staging.bench.moq.dev` preview
  prefix with manual promotion; keep cron publishing directly from raw `main`).

Implementation steps:

- **Respect GitHub Actions schedule and environment constraints**:
  - `on: schedule:` executes `.github/workflows/bench.yml` from `main`, and the
    `publish` GitHub environment and `public-bench` runner group are restricted
    to `bench.yml` on `main` (`publish/README.md`). Keep `github.ref ==
    'refs/heads/main'` on the job trigger guards (`measure`, `upload`), and
    select the checked-out commit inside `actions/checkout`:
    - `schedule` and `workflow_dispatch` with `action == 'run'`: check out
      `ref: release/bench` (failing closed if `release/bench` does not exist).
    - `action == 'rehearse'`: check out `main` (so rehearsals always validate
      `main` before advancing `release/bench`).
    - `action == 'publish'` and `action == 'deploy'`: keep checking out `main`
      so site deploys and publisher bug fixes on `main` work as today. Preserve
      `publish/README.md`'s rule that any kept sealed run must be published (or
      explicitly closed out) **before** changing `main`'s active epoch,
      `SCHEMA_VERSION`, matrix, or `moq` pin (staged `--epoch N` work keeps
      `active` unchanged until cutover, so `main` stays compatible with
      `release/bench` throughout staging; if a sealed `release/bench` run ever
      only needs a retry after an interrupted upload, `run_attempt > 1` on the
      original workflow run retries `upload` directly on `release/bench`).
- **Keep `build` and `deploy` on `main` across every action**:
  - Pin ONLY `measure` and `upload` (for `schedule` and `action == 'run'`,
    including `run_attempt > 1` upload retries) to `release/bench`.
  - Keep `build` and `deploy` checking out `main` for every action (`schedule`,
    `run`, `publish`, `deploy`) so a scheduled monthly run can never roll back
    site fixes that were already deployed to `bench.moq.dev` from `main`.
- **Prevent `main` workflow YAML drift from breaking `release/bench`**:
  - Because `on: schedule:` always runs `.github/workflows/bench.yml` from
    `main` against the `release/bench` checkout, move checkout-coupled measure
    and upload shell commands (adapter pre-builds, `runner.test_runner.Netns`,
    `run.machine()`, `runner`/`runner.voice`, `publish check`/`upload`) behind
    a thin stable script inside the checked-out repository (or document and
    enforce in `site/test/workflow.test.ts` that `bench.yml` calls a stable
    in-repo entrypoint) so renaming internal Python modules or flags on `main`
    cannot break the next cron on an older `release/bench` commit.
- **Enforce strict fast-forward ancestry and pin measured commit across jobs**:
  - In `measure`, fetch `origin/main` (with enough history for ancestry check,
    or `fetch-depth: 0`) and fail closed unless
    `git merge-base --is-ancestor HEAD origin/main` succeeds—preventing
    `release/bench` from ever diverging from `main`.
  - Expose `commit: ${{ steps.name.outputs.commit }}` (`git rev-parse HEAD`)
    from `measure`. On `schedule` and `action == 'run'`, have `upload` check
    out `needs.measure.outputs.commit` (falling back to `release/bench` on
    `run_attempt > 1` when `measure` is skipped) with `fetch-depth: 0` so
    upload validation runs the exact measured release revision while `build`
    and `deploy` stay on `main`.
- **Add promotion tooling and documentation (`publish/README.md`, `AGENTS.md`)**:
  - Add a clean `publish/README.md` section (under `One-time setup` and `The
    workflow`) documenting one-time creation of `release/bench` on GitHub
    (protected against force-push / non-fast-forward updates) and the exact
    promotion command (`git push origin <verified-main-sha>:refs/heads/release/bench`)
    after a green `just ci` + `rehearse` run, plus updating `AGENTS.md` to name
    `release/bench` once it is live.
  - Note clearly that once `release/bench` gates scheduled publication, new
    epochs on `main` no longer require keeping legacy-epoch compatibility
    branches in adapters solely to keep the monthly cron green.
- **Update workflow tests (`site/test/workflow.test.ts`)**:
  - Verify `measure` and `upload` check out `release/bench` (or the measured
    release commit) on `schedule` and `action == 'run'`, `rehearse` checks out
    `main`, `build` and `deploy` ALWAYS check out `main`, `measure` enforces
    `git merge-base --is-ancestor HEAD origin/main` (failing closed on a
    non-ancestor ref), and every existing secret-isolation, artifact-ID
    chaining, rehearsal-isolation, and `publish`/`deploy` safety test remains
    intact.
  - Run `just check` and `just ci`.

## Hosts

- linux - runs `site/test/workflow.test.ts`, `just check`, and `just ci`

## Related

- [Publish the first A/V run and launch bench.moq.dev](/quest/m1/site-and-schedule.md) - promotes `release/bench` after green rehearsal and enables the A/V monthly cron
- [Revert PR #278 to restore clean Voice Epoch 3 and unblock Epoch 4](/quest/m3/revert-voice-epoch-4-rebind-and-clocks.md) - restores clean Voice Epoch 3 before promoting `release/bench`
- [Verify and cut over to Voice Epoch 4](/quest/m3/verify-voice-epoch-4.md) - promotes `release/bench` once Voice Epoch 4 rehearsal is green
- [Verify Epoch 2 HLS, QMux WebSocket, latency budgets, and TCP bufferbloat](/quest/m4/verify-epoch-2-hls-ws-and-bundle.md) - promotes `release/bench` once A/V Epoch 2 rehearsal is green
- [Verify and cut over to Voice Epoch 5](/quest/m5/verify-voice-epoch-5.md) - promotes `release/bench` once Voice Epoch 5 rehearsal is green
