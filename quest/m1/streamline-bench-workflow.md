# [XS] Streamline bench.yml workflow and drop bun install from deploy

## Goal

Cut `.github/workflows/bench.yml` `deploy` latency ~2.5x and tighten secret
isolation by providing `wrangler` from `devShells.publish` (removing
`bun install` from the job holding `CLOUDFLARE_API_TOKEN`), exporting
`nix print-dev-env` once per job, and parallelizing adapter builds in `measure`.

## Plan

Settled 2026-12-25 (maintainer, `/quest-plan`):

- ✅ Schedule this workflow optimization in its own quest waiting on
  [moq-dev/bench#139](https://github.com/moq-dev/bench/pull/139) (stacked on
  [moq-dev/bench#129](https://github.com/moq-dev/bench/pull/129)) to avoid
  rebase conflicts in `.github/workflows/bench.yml`, `flake.nix`, and
  `site/test/workflow.test.ts` (rejected: land on `main` immediately; drop
  workflow optimization).

Implementation steps:

1. Add `pkgs.wrangler` to `devShells.publish` (or a dedicated `devShells.deploy`)
   in `flake.nix` so the `deploy` job deploys `site/dist` directly with
   `wrangler deploy --env live` without running `bun install --cwd site`.
2. In `.github/workflows/bench.yml`, evaluate the Nix devShell once per job
   (`nix print-dev-env` or single-step environment export) instead of invoking
   `nix develop --command` 8–10 separate times in `measure` and multiple times
   in `upload`/`build`/`deploy`, and run independent adapter build commands in
   parallel during `measure` prep.
3. Update `site/test/workflow.test.ts` to assert that `deploy` runs no
   `bun`/`npm` package install alongside `CLOUDFLARE_API_TOKEN` while keeping
   all four-job secret-isolation guards passing.
4. Run `just check` and `just ci`.

## Waiting

- moq-dev/bench: [moq-dev/bench#139](https://github.com/moq-dev/bench/pull/139) (stacked on [moq-dev/bench#129](https://github.com/moq-dev/bench/pull/129)) is merged so `.github/workflows/bench.yml`, `flake.nix`, and `site/test/workflow.test.ts` do not conflict. Check: both PRs are merged on `main`.

## Related

- [Scope quest.toml cache paths and move MoQ JS bundles to adapter builds](/quest/m0/scope-quest-test-cache-and-bundles.md) - optimizes local `quest test` and dev-shell caching
- [Publish the first A/V run and launch bench.moq.dev](/quest/m1/site-and-schedule.md) - runs `bench.yml` for the first publication
