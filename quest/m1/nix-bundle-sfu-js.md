# [M] Bundle LiveKit and mediasoup JS dependencies in Nix

## Goal

Package the pinned JS dependencies for `webrtc-livekit-sfu`,
`voice-webrtc-livekit`, and `webrtc-mediasoup-sfu` as hermetic Nix derivations
in `flake.nix` (matching `moq-js-relay` and `voice-moq-js`) so `nix develop`
makes every A/V and Voice adapter ready to run with zero manual `npm ci` or
`bun install` steps.

## Plan

Decided 2026-12-25 (maintainer, `/quest-plan`):

- ✅ Bundle `livekit-client` and `mediasoup`/`mediasoup-client` JS dependencies
  hermetically via Nix fixed-output derivations in `flake.nix` and delete the
  imperative `npm ci` / `bun install` setup steps from `bench.yml`,
  `quest.toml`, and `adapters/webrtc-mediasoup-sfu/build` (rejected: auto-run
  `npm ci`/`bun install` inside `runner/build.py` at runtime, which mutates the
  working tree and requires network access during benchmark runs).

Implementation steps:

1. **Add shared LiveKit client Nix derivation (`adapters/webrtc-livekit-sfu/client.nix`)**:
   - Both `adapters/webrtc-livekit-sfu/package.json` and
     `adapters/voice-webrtc-livekit/package.json` pin `livekit-client` `2.26.3`
     with `bun.lock`. Build one shared fixed-output derivation installing
     `livekit-client` from the lockfile with `--ignore-scripts` and exposing
     `livekit-client.umd.js` and `package.json` via `BENCH_LIVEKIT_CLIENT` in
     `flake.nix`.
   - Point `adapters/webrtc-livekit-sfu/driver.mjs` and
     `adapters/voice-webrtc-livekit/session.mjs` at `process.env.BENCH_LIVEKIT_CLIENT`
     instead of local `node_modules/`. Remove the duplicate `bun.lock` /
     `package.json` in `adapters/voice-webrtc-livekit/` if nothing else reads
     it, keeping a single lockfile pin.

2. **Add mediasoup JS Nix derivation (`adapters/webrtc-mediasoup-sfu/package.nix`)**:
   - Fetch the pinned JS packages from `adapters/webrtc-mediasoup-sfu/package-lock.json`
     with `--ignore-scripts` (matching `.npmrc`, since `worker.nix` already
     pins `mediasoup-worker`) and bundle `peer.js` with `esbuild` during the
     Nix build (externalizing `./media.mjs` and `./webrtc-stats.mjs`), exposing
     the store output via `BENCH_MEDIASOUP_SFU` in `flake.nix`.
   - Update `adapters/webrtc-mediasoup-sfu/run` and `sfu.mjs` to read the
     bundled `peer.js` and `mediasoup` module from `BENCH_MEDIASOUP_SFU`
     (setting `NODE_PATH` or resolving directly from the store path) and delete
     `adapters/webrtc-mediasoup-sfu/build`.

3. **Clean up CI, `quest.toml`, and tests**:
   - Add the new `.nix` files and `adapters/webrtc-mediasoup-sfu/peer.js` /
     `adapters/webrtc-livekit-sfu/bun.lock` to `quest.toml`'s `[repo].shell`
     list so dev-shell task caching invalidates cleanly on changes.
   - Remove the imperative `npm ci --prefix adapters/webrtc-mediasoup-sfu` and
     `bun install --cwd adapters/*livekit*` steps from `quest.toml`
     (`build-live`, `voice-webrtc-livekit-live`) and
     `.github/workflows/bench.yml` (coordinating cleanly with open PR #129 if
     not yet merged).
   - Update `adapters/test_build.py`, `adapters/test_install_scripts.py`,
     `site/test/workflow.test.ts`, and adapter READMEs.

4. **Verify**:
   - Test in a fresh worktree with zero `adapters/*/node_modules` directories
     present that `nix develop --command just check` and
     `nix develop --command just ci` pass end-to-end.

## Hosts

- linux - `mediasoup-worker`, `livekit-server`, and live SFU tests run on Linux

## Related

- [Add one-command repro CLI, preflight doctor, and quest-free just recipes](/quest/m1/one-command-repro-and-doctor.md) - relies on zero-install `nix develop` for out-of-the-box local runs
