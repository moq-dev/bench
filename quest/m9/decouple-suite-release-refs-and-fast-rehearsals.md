# [S] Decouple suite release refs and allow 1-seed non-cutover rehearsals

## Goal

Cut dedicated `public-bench` CI VM burn by ~12–20 VM-hours/week (out of 31.7h/week
currently spent in `rehearse av` 21.8h + `rehearse voice` 6.3h + `rehearse voice
epoch 4` 3.6h) by decoupling A/V and Voice release promotion branches and
allowing fast 1-seed rehearsals for routine non-cutover promotions while keeping
all published `run`s strictly 3-seed (`AGENTS.md` Rule 5), keeping full 3-seed
rehearsals mandatory for cutovers (and both suites for shared cutovers), and
making 1-seed rehearsals mechanically non-publishable and distinguishable in
GitHub Actions run titles.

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
  - Update `publish/README.md`, `AGENTS.md`, `site/test/workflow.test.ts`, and
    every still-open quest that references `release/bench` (including
    `quest/m4/verify-epoch-2-hls-ws-and-bundle.md:89`,
    `quest/m6/verify-voice-epoch-5.md:50`, and any other open quests naming
    `release/bench` at implementation time) so no quest pushes to the retired
    branch.
  - Document and enforce in `publish/README.md` that **shared cutovers** (`moq`
    pin bumps in `flake.lock`, changes to `publish/ci/measure` or
    `publish/ci/upload`, or changes to `pull` / shared site-data contracts)
    MUST still pass full 3-seed rehearsals and advance **both** `release/av`
    and `release/voice` before either cron runs, so recovery publishing from
    `main` can never collide with an older suite ref.
- **Add non-publishable 1-seed rehearsal mode for routine non-cutover promotions**
  (if selected below):
  - Add an explicit `--rehearse-seeds <n>` (or `--rehearsal-seed 1`) flag to
    `runner/__main__.py` and `runner/voice/run.py` that stays in non-diagnostic
    rehearsal mode, writes `index.json` marked with `"rehearsal": true` and the
    rehearsed seed subset (e.g., `[1]`), and is **unconditionally refused** by
    `publish upload` (and by default `publish check` without
    `--allow-rehearsal-seeds 1`). Plain `--seed` stays diagnostic-only (no
    `index.json`), and `publish upload` never weakens its full-3-seed,
    non-rehearsal check (`AGENTS.md` Rule 5).
  - Add an optional `seeds` choice input (`all` default, `1`) to
    `.github/workflows/bench.yml`, honored ONLY when `inputs.action == 'rehearse'`
    (rejected/ignored on `run` and schedules) and passed through
    `publish/ci/measure run` and `publish/ci/measure check`.
  - Include the seed override in `bench.yml`'s `run-name` (e.g., `rehearse av
    seeds 1` / `rehearse voice seeds 1`) so the default cutover promotion query
    (`displayTitle == "rehearse av"` or `"rehearse voice"` in
    `publish/README.md` under `Promoting a release`) NEVER matches a 1-seed rehearsal.
  - Cover the `run-name` distinction, `seeds=1` rejection on `run`, and
    `publish upload` refusal of rehearsal `index.json` in
    `site/test/workflow.test.ts` and `publish/test_publish.py`.
- Verify `site/test/workflow.test.ts`, `publish/test_publish.py`, `just check`,
  and `just ci`.

## Waiting

- Maintainer: Which rehearsal and release-branch changes should we adopt to reduce `public-bench` VM rehearsal burn?
  - Split `release/bench` into `release/av` + `release/voice` AND add a non-publishable `seeds=1` rehearsal mode (with distinct `rehearse <suite> seeds 1` run-name) for non-cutover promotions while keeping full 3-seed rehearsals mandatory for cutovers and both refs for shared cutovers (Recommended) - eliminates cross-suite rehearsals (~9h/week) and cuts routine rehearsal duration by 3x (~2h A/V, ~1h Voice) while preserving 3-seed published runs and preventing cutovers from accepting 1-seed runs
  - Split `release/bench` into `release/av` + `release/voice` only, keeping every rehearsal at 3 seeds - eliminates cross-suite waste with zero runner/verifier changes
  - Keep one shared `release/bench` branch and only add the non-publishable `seeds=1` rehearsal mode for non-cutover promotions - avoids managing two release branches while cutting routine rehearsal time by 3x

## Required

- [Verify and cut over to Voice Epoch 4](/quest/m3/verify-voice-epoch-4.md) - freezes `publish/ci/measure` and `.github/workflows/bench.yml` until the rehearsed Epoch 4 cutover completes

## Related

- [Push bench Nix devShell closure to binary cache to eliminate 16-minute cold CI rebuilds](/quest/m9/cache-bench-nix-devshell-in-binary-cache.md) - cuts 16m from every `rehearse` and `run` VM job
- [Move heavy multi-scenario live netem matrices to async nightly and release-gate tiers](/quest/m9/tier-heavy-live-matrices-and-calibration-async.md) - requires `just ci-release` before promoting release refs
