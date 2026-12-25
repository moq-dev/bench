# [M] Bundle LiveKit and mediasoup JS dependencies in Nix

## Goal

Package the pinned JS dependencies for `webrtc-livekit-sfu`,
`voice-webrtc-livekit`, and `webrtc-mediasoup-sfu` as hermetic fixed-output Nix
derivations in `flake.nix` (matching `moq-js-relay` and `voice-moq-js`'s
fixed-output `node_modules`) so `nix develop` makes every A/V and Voice adapter
ready to run with zero manual `npm ci` or `bun install` steps while keeping live
`.js` source edits out of `devShells.default`.

## Plan

Decided 2026-12-25 (maintainer, `/quest-plan`, reconciled with
`scope-quest-test-cache-and-bundles.md`):

- ✅ Bundle `livekit-client` and `mediasoup`/`mediasoup-client` JS dependencies
  hermetically via fixed-output Nix `node_modules` derivations in `flake.nix`
  and delete the imperative `npm ci` / `bun install` setup steps from
  `bench.yml` and `quest.toml`, while keeping `adapters/webrtc-mediasoup-sfu/build`
  as a fast offline `esbuild` step into `.tmp/` (rejected: auto-run `npm ci`/
  `bun install` inside `runner/build.py` at runtime; bundle live `peer.js` inside
  `devShells.default`, which rebuilds the dev shell and busts all 35 task caches
  on every `peer.js` edit).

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

2. **Add mediasoup fixed-output `node_modules` Nix derivation (`adapters/webrtc-mediasoup-sfu/package.nix`)**:
   - Fetch only the pinned JS packages from
     `adapters/webrtc-mediasoup-sfu/package-lock.json` with `--ignore-scripts`
     (matching `.npmrc`, since `worker.nix` already pins `mediasoup-worker`),
     exposing the immutable `node_modules` store output via
     `BENCH_MEDIASOUP_SFU` in `flake.nix`. Do not bundle live
     `adapters/webrtc-mediasoup-sfu/peer.js` inside the Nix derivation.
   - Update `adapters/webrtc-mediasoup-sfu/build` to run offline `esbuild`
     against `BENCH_MEDIASOUP_SFU` (zero `npm ci` or network access, writing
     into `.tmp/` matching `moq-js-relay/build` and `voice-moq-js/build`), and
     update `adapters/webrtc-mediasoup-sfu/run` and `sfu.mjs` to resolve the
     `mediasoup` module from `BENCH_MEDIASOUP_SFU` (`NODE_PATH` or store path).

3. **Clean up CI, `quest.toml`, and tests**:
   - Add the new `.nix` files and `adapters/webrtc-livekit-sfu/bun.lock` (not
     `adapters/webrtc-mediasoup-sfu/peer.js`) to `quest.toml`'s `[repo].shell`
     list so dev-shell task caching invalidates only on lockfile or derivation
     changes.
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
- [Scope quest.toml cache paths and move MoQ JS bundles to adapter builds](/quest/m0/scope-quest-test-cache-and-bundles.md) - shares the fixed-output `node_modules` in Nix + offline `adapters/*/build` bundle boundary
