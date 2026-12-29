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
      so publisher/site fixes landed on `main` can publish sealed runs or
      rebuild the site (`publish/__main__.py:measured()` checks
      `git merge-base <commit> HEAD == <commit>`, which succeeds for any
      fast-forwarded `release/bench` commit because it is an ancestor of
      `main`).
- **Enforce strict fast-forward ancestry and pin measured commit across jobs**:
  - In `measure`, fetch `origin/main` (shallow history sufficient for
    `merge-base --is-ancestor`, or `fetch-depth: 0`) and fail closed unless
    `git merge-base --is-ancestor HEAD origin/main` succeeds—preventing
    `release/bench` from ever diverging from `main`.
  - Expose `commit: ${{ steps.name.outputs.commit }}` (`git rev-parse HEAD`)
    from `measure`.
  - On `schedule` and `action == 'run'` (including `run_attempt > 1` retries of
    `upload`), have `upload` and `build` check out `ref: release/bench` (or
    `needs.measure.outputs.commit` with `fetch-depth: 0`) so upload/report/site
    build run the exact verified release revision alongside the measured bundle,
    while `action == 'publish'` and `action == 'deploy'` use `main`.
- **Add promotion tooling and documentation (`justfile`, `publish/README.md`)**:
  - Add a clean `publish/README.md` section (under `One-time setup` and `The
    workflow`) documenting one-time creation of `release/bench` on GitHub
    (protected against force-push / non-fast-forward updates) and the exact
    promotion command (`git push origin <verified-main-sha>:refs/heads/release/bench`)
    after a green `just ci` + `rehearse` run.
  - Note clearly that once `release/bench` gates scheduled publication, new
    epochs on `main` no longer require keeping legacy-epoch compatibility
    branches in adapters solely to keep the monthly cron green.
- **Update workflow tests (`site/test/workflow.test.ts`)**:
  - Verify `measure` checks out `release/bench` on `schedule` and `action ==
    'run'`, checks out `main` on `rehearse`, enforces `git merge-base
    --is-ancestor HEAD origin/main`, and fails closed if `release/bench` is not
    an ancestor of `origin/main`.
  - Preserve every existing secret-isolation, artifact-ID chaining,
    rehearsal-isolation, and `publish`/`deploy` safety test.
  - Run `just check` and `just ci`.

## Hosts

- linux - runs `site/test/workflow.test.ts`, `just check`, and `just ci`

## Related

- [Publish the first A/V run and launch bench.moq.dev](/quest/m1/site-and-schedule.md) - enables the A/V monthly cron in `bench.yml` after first launch
- [Revert PR #278 to restore clean Voice Epoch 3 and unblock Epoch 4](/quest/m3/revert-voice-epoch-4-rebind-and-clocks.md) - restores clean Voice Epoch 3 before promoting `release/bench`
- [Verify and cut over to Voice Epoch 4](/quest/m3/verify-voice-epoch-4.md) - promotes `release/bench` once Voice Epoch 4 rehearsal is green
