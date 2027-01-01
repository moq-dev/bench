# [S] Decouple suite release refs and allow 1-seed non-cutover rehearsals

## Goal

Cut dedicated `public-bench` CI VM burn by ~12–20 VM-hours/week (out of 31.7h/week
currently spent in `rehearse av` 21.8h + `rehearse voice` 6.3h + `rehearse voice
epoch 4` 3.6h) by decoupling A/V and Voice release promotion branches and
allowing fast 1-seed rehearsals for routine non-cutover promotions while keeping
all published `run`s strictly 3-seed (`AGENTS.md` Rule 5) and keeping full
3-seed rehearsals mandatory for epoch, schema, matrix, or `moq`-pin cutovers.

## Plan

7-day telemetry grounding (`moq-dev/bench`, 45.3h total CI VM run time):
- `rehearse av / measure` consumed 21.8h across 5 runs (passing run `52918320734`
  took 5h58m for 92 cells × 3 seeds = 276 captures), and `rehearse voice / measure`
  consumed 6.3h across 3 runs (~2h55m per passing run).
- Today `publish/README.md` couples both suites onto one `release/bench` branch,
  forcing a full 3-seed `rehearse av` (~6h) AND a full 3-seed `rehearse voice`
  (~3h) on the exact same `main` commit before either suite can promote—even
  when only one suite changed.

Implementation steps (once the maintainer chooses the promotion policy below):

- **Split `release/bench` into per-suite branches `release/av` and `release/voice`**:
  - Protect `refs/heads/release/av` and `refs/heads/release/voice` with the same
    non-fast-forward / no-deletion ruleset as `release/bench` (keeping
    `release/bench` untouched until both per-suite refs are bootstrapped and
    verified, then retiring it cleanly).
  - Update `.github/workflows/bench.yml` so `av` schedules and `run` dispatches
    check out `refs/heads/release/av` and `voice` schedules and `run` dispatches
    check out `refs/heads/release/voice`, keeping the `git merge-base --is-ancestor
    HEAD refs/remotes/origin/main` guard intact.
  - Update `publish/README.md`, `AGENTS.md`, and `site/test/workflow.test.ts` to
    reflect independent per-suite promotion (A/V changes only need `rehearse av`
    to advance `release/av`; Voice changes only need `rehearse voice` to advance
    `release/voice`).
- **Add optional 1-seed rehearsal mode for routine non-cutover promotions** (if
  selected below):
  - Add an optional `seeds` input (e.g., `all` default vs `1`) to
    `.github/workflows/bench.yml` honored ONLY when `inputs.action == 'rehearse'`
    (refused/ignored on `run` and schedules so published runs always measure all
    3 deterministic seeds per `AGENTS.md` Rule 5).
  - Pass `--seed 1` in `publish/ci/measure run` when rehearsing 1 seed, and
    document in `publish/README.md` that epoch, `SCHEMA_VERSION`, matrix, and
    `moq`-pin cutovers still require full 3-seed rehearsals (`seeds=all`).
- Verify `site/test/workflow.test.ts`, `just check`, and `just ci`.

## Waiting

- Maintainer: Which rehearsal and release-branch changes should we adopt to reduce `public-bench` VM rehearsal burn?
  - Split `release/bench` into `release/av` + `release/voice` AND add a `seeds=1` rehearsal option for non-cutover promotions while keeping 3-seed rehearsals mandatory for cutovers (Recommended) - eliminates cross-suite rehearsals (~9h/week) and cuts routine rehearsal duration by 3x (~2h A/V, ~1h Voice) while preserving 3-seed published runs and 3-seed cutover verification
  - Split `release/bench` into `release/av` + `release/voice` only, keeping every rehearsal at 3 seeds - eliminates cross-suite waste with zero change to rehearsal seed count
  - Keep one shared `release/bench` branch and only add a `seeds=1` rehearsal option for non-cutover promotions - avoids managing two release branches while cutting routine rehearsal time by 3x

## Related

- [Push `bench` Nix devShell closure to binary cache to eliminate 16-minute cold CI rebuilds](/quest/m3/cache-bench-nix-devshell-in-binary-cache.md) - cuts 16m from every `rehearse` and `run` VM job
- [Move heavy multi-scenario live netem matrices and all-epoch calibration to async tiers](/quest/m3/tier-heavy-live-matrices-and-calibration-async.md) - requires `just ci-release` before promoting release refs
