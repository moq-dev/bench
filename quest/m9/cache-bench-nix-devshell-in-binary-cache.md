# [S] Push bench Nix devShell closure to binary cache to eliminate 16-minute cold CI rebuilds

## Goal

Eliminate the ~16 minutes of 100%-CPU Rust and JS compilation (`moq-cli` with
`kodecs-h264-encode`, `moq-relay`, `playwright-core`, `mediasoup-sfu`,
`livekit-client`, `voice-moq-js-modules`, and `visqol`) repeated from scratch on
every wiped `public-bench` VM run of `.github/workflows/bench.yml` (`~4.3h/week`
across 16 runs, plus ~50% of wall time on fast-failing Clean runs) by fixing
binary-cache substitution on `public-bench` and pushing `bench`'s custom
`x86_64-linux` devShell closures to `nix.moq.dev` / `nix.kixel.quest` whenever
`main` updates Nix inputs.

## Plan

Verified from `.github/workflows/bench.yml` run `52918320734` (`rehearse av`,
2026-12-31):
- `Prepare the Nix environment` took `15m45s` (`09:15:09Z..09:30:54Z`), compiling
  `moq-cli-0.22.12` (overridden in `flake.nix:71-73` with `buildFeatures ++ [
  "kodecs-h264-encode" ]`), `moq-relay-0.22.7`, `playwright-core-1.66.1` (custom
  `nixpkgs-playwright` overlay), `mediasoup-sfu`, `livekit-client`, and
  `voice-moq-js-modules` from source on the ephemeral runner.
- Every subsequent `measure` job (`52918331738` Voice `15m52s`, `53166039298`
  A/V `15m50s`) repeated the exact same 16-minute build.
- Importantly, `flake.nix` consumes `moq.packages.${system}.moq-relay`
  unmodified and `flake.lock` resolves `moq`'s nixpkgs through `moq`'s own
  `quest` input (not `bench`'s `nixpkgs.follows`), yet `moq-relay` STILL built
  from source while `4b4nxspmckkkvfqcw2by7rf44yz826lj-source` substituted from
  `https://nix.moq.dev`. Therefore the quest MUST first verify why `moq-relay`
  missed the binary cache on `public-bench` (ignored `nixConfig` / missing
  `--accept-flake-config` in `publish/ci/measure prepare`, untrusted runner user
  for `extra-substituters`, or uncached pinned `moq` revision on `nix.moq.dev`)
  before relying on a new cache-push workflow alone.

Settled architecture (mirroring `moq-dev/moq/.github/workflows/cache.yml`'s
secret-isolated signing boundary):

- ✅ Never give the `public-bench` measuring VM or any PR job a binary-cache
  write token (`publish/README.md` security model).
- ✅ First diagnose and fix binary-cache substitution on `public-bench`:
  - Check whether `public-bench` trusts `nix.moq.dev` and `nix.kixel.quest` in
    system `nix.conf` and whether `publish/ci/measure prepare` needs
    `--accept-flake-config` (or explicit `--option extra-substituters` /
    runner `nix.conf` update) so `nix print-dev-env` actually substitutes from
    both caches without building cached derivations from source.
  - Note: editing `publish/ci/measure` is a cutover per `publish/README.md`
    (requires rehearsal and promotion before the next cron).
- ✅ Add a `main`-only workflow (`.github/workflows/nix-cache.yml`) triggered on
  `push` to `main` touching `flake.nix`, `flake.lock`, `adapters/**/*.nix`,
  `adapters/webrtc-{livekit,mediasoup}-sfu/{package.json,bun.lock,package-lock.json}`,
  or `grader/visqol.nix` (plus `workflow_dispatch`):
  - **Job 1 (`build`, `ubuntu-24.04`, zero secrets)**: evaluates and builds
    `devShells.x86_64-linux.default` and `devShells.x86_64-linux.publish`,
    exports the closure requisites via `nix-store --export`, and uploads the
    NAR as a short-lived artifact.
  - **Job 2 (`push`, `ubuntu-24.04`, protected `main`-only environment with cache
    write secret)**: downloads the artifact by ID, imports it into the Nix store,
    and pushes the paths to `nix.moq.dev` or `nix.kixel.quest` (matching
    `flake.nix:6-13`).
- ✅ Verify in a real `rehearse` run that `Prepare the Nix environment`
  substitutes `moq-cli`, `moq-relay`, `playwright-core`, `mediasoup-sfu`,
  `livekit-client`, and `voice-moq-js-modules` with zero Rust compilation and
  completes in <2 minutes.
- Add workflow contract coverage in `site/test/workflow.test.ts` updating
  the workflow-trigger check (`lines 69-73`, per 2027-01-02 maintainer
  trust-boundary decision) to allow `push` strictly on `refs/heads/main` with
  path filters for `nix-cache.yml` only (while keeping zero `pull_request`
  triggers and zero `push` triggers on `bench.yml` or any other workflow),
  verifying `build` holds zero secrets, `push` runs in a protected `main`-only
  environment, and all actions pin full commit SHAs.

## Waiting

- Maintainer (action): Confirm which binary cache (`nix.moq.dev` vs `nix.kixel.quest`) should hold `moq-dev/bench`'s `x86_64-linux` devShell closures, verify `public-bench`'s Nix runner config trusts both substituters, and provision the cache-push secret on a `main`-only GitHub environment in `moq-dev/bench` (matching `moq-dev/moq`'s `cache.yml` signing environment). Verify: `gh api repos/moq-dev/bench/environments` lists the cache-push environment with the push token configured.

## Required

- [Verify and cut over to Voice Epoch 4](/quest/m3/verify-voice-epoch-4.md) - freezes `publish/ci/measure` until the rehearsed Epoch 4 cutover completes

## Related

- [Decouple suite release refs and allow 1-seed non-cutover rehearsals](/quest/m9/decouple-suite-release-refs-and-fast-rehearsals.md) - cuts the total number and duration of `measure` runs alongside eliminating per-run Nix rebuilds
