# [S] Push bench Nix devShell closure to binary cache to eliminate 16-minute cold CI rebuilds

## Goal

Eliminate the ~16 minutes of 100%-CPU Rust and JS compilation (`moq-cli` with
`kodecs-h264-encode`, `moq-relay`, `playwright-core`, `mediasoup-sfu`,
`livekit-client`, `voice-moq-js-modules`, and `visqol`) repeated from scratch on
every wiped `public-bench` VM run of `.github/workflows/bench.yml` (`~4.3h/week`
across 16 runs, plus ~50% of wall time on fast-failing Clean runs) by pushing the
`x86_64-linux` devShell closure to `nix.moq.dev` / `nix.kixel.quest` whenever
`main` updates Nix inputs.

## Plan

Verified from `.github/workflows/bench.yml` run `52918320734` (`rehearse av`,
2026-12-31):
- `Prepare the Nix environment` took `15m45s` (`09:15:09Z..09:30:54Z`), compiling
  `moq-cli-0.22.12` (overridden in `flake.nix:60-64` with `buildFeatures ++ [
  "kodecs-h264-encode" ]`), `moq-relay-0.22.7` (re-keyed by `nixpkgs.follows =
  "quest/nixpkgs"`), `playwright-core-1.66.1` (custom `nixpkgs-playwright`
  overlay), `mediasoup-sfu`, `livekit-client`, and `voice-moq-js-modules` from
  source on the ephemeral runner.
- Every subsequent `measure` job (`52918331738` Voice `15m52s`, `53166039298`
  A/V `15m50s`) repeated the exact same 16-minute build.

Settled architecture (mirroring `moq-dev/moq/.github/workflows/cache.yml`'s
secret-isolated signing boundary):

- ✅ Never give the `public-bench` measuring VM or any PR job a binary-cache
  write token (`publish/README.md` security model).
- ✅ Add a `main`-only workflow (e.g., `.github/workflows/nix-cache.yml`)
  triggered on `push` to `main` touching `flake.nix`, `flake.lock`,
  `adapters/**/*.nix`, `adapters/webrtc-{livekit,mediasoup}-sfu/{package.json,bun.lock,package-lock.json}`,
  or `grader/visqol.nix` (plus `workflow_dispatch`):
  - **Job 1 (`build`, `ubuntu-24.04`, zero secrets)**: evaluates and builds
    `devShells.x86_64-linux.default` and `devShells.x86_64-linux.publish` (using
    `nix print-dev-env` / `nix build .#devShells.x86_64-linux.default`), exports
    the closure requisites via `nix-store --export`, and uploads the NAR as a
    short-lived artifact.
  - **Job 2 (`push`, `ubuntu-24.04`, protected `main`-only environment with cache
    write secret)**: downloads the artifact by ID, imports it into the Nix store,
    and pushes the paths to `nix.moq.dev` or `nix.kixel.quest` (matching
    `flake.nix:6-13`).
- ✅ Keep `publish/ci/measure prepare` unchanged except verifying it substitutes
  cleanly from the cache with no Rust compilation when `main`'s closure is warm.
- Add workflow contract coverage in `site/test/workflow.test.ts` verifying the
  new workflow only runs on `refs/heads/main`, isolates build from cache-write
  secrets, and pins action SHAs.

## Waiting

- Maintainer (action): Confirm which binary cache (`nix.moq.dev` vs `nix.kixel.quest`) should hold `moq-dev/bench`'s `x86_64-linux` devShell closures and provision its push secret on a `main`-only GitHub environment in `moq-dev/bench` (matching `moq-dev/moq`'s `cache.yml` signing environment). Verify: `gh api repos/moq-dev/bench/environments` lists the cache-push environment with the push token configured.

## Related

- [Decouple suite release refs and allow 1-seed non-cutover rehearsals](/quest/m3/decouple-suite-release-refs-and-fast-rehearsals.md) - cuts the total number and duration of `measure` runs alongside eliminating per-run Nix rebuilds
