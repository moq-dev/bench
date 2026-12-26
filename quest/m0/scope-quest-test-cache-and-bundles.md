# [M] Scope quest.toml cache paths and move MoQ JS bundles to adapter builds

## Goal

Scope every `quest.toml` task's `paths` (and `dev_shell = "publish"` for
`publish` and `site`) so edits only re-run affected suites, and move MoQ JS
page/agent bundling out of `devShells.default` into `adapters/*/build` so JS
adapter edits neither rebuild the dev shell nor invalidate all 35 task caches.

## Plan

Settled 2026-12-25 (maintainer, `/quest-plan`):

- ✅ Keep only the fixed-output `node_modules` and `moq-libav` derivations in
  Nix (`flake.nix`), and bundle `moq-js-relay` and `voice-moq-js` via
  `adapters/*/build` into `.tmp/` matching `adapters/webrtc-mediasoup-sfu/build`
  (rejected: split separate Nix devShells keeping JS bundles in Nix).

Implementation steps:

1. **Decouple MoQ JS source bundling from `devShells.default`**:
   - Update `adapters/voice-moq-js/package.nix`, `adapters/moq-js-relay/package.nix`,
     and `flake.nix` so `devShells.default` exports only immutable fixed-output
     inputs (`modules`, `moq-libav`, pinned `moq` source/revision, and
     `@moq/web-transport` version) instead of deriving bundles from live
     repository `.js`/`.ts` files.
   - Add executable `adapters/moq-js-relay/build` and `adapters/voice-moq-js/build`
     scripts (using `flock` and atomic rename into `.tmp/`, matching
     `adapters/webrtc-mediasoup-sfu/build`) and wire `adapters/moq-js-direct/run`,
     `adapters/moq-js-relay/run`, `adapters/moq-js-relay/driver.mjs`, and
     `adapters/voice-moq-js/run` to consume the `.tmp/` bundles (with
     `moq-js-direct` invoking or sharing `moq-js-relay/build`). Keep
     `runner/build.py` and `adapters/test_build.py` building before captures and
     forbidding compilers/bundlers during captures.
   - Remove the 6 JS/TS source files (`adapters/voice-moq-js/{agent.ts,clock.ts,synthesizer.ts,page.js,speaker.mjs}`,
     `adapters/moq-js-relay/page.js`) from `[repo].shell` in `quest.toml`.
2. **Scope `quest.toml` `paths` and `dev_shell`**:
   - Replace coarse `exclude`-only definitions across `quest.toml` with explicit
     `paths` matching each task's real transitive inputs (including non-imported
     inputs read or executed by path, such as `include_str!` targets like
     `profiles/voice-epoch-1/policy.toml` and `flake.lock`, adapter `build`/
     `run` scripts, and fixtures), plus `install-scripts` (`**/package.json`,
     `**/package-lock.json`, `**/bun.lock`, `**/.npmrc`,
     `adapters/test_install_scripts.py`) and `chromium-webtransport`
     (`adapters/chromium/webtransport.test.mjs`, `flake.nix`, `flake.lock`),
     which currently lack both `paths` and `exclude`.
   - Keep broad tree-matching `paths` (e.g., `adapters/**` for
     `shipping-chromium`) or `exclude` for directory-scanning and cross-adapter
     tasks (`shipping-chromium`, `build`, `build-live`) so adding a new adapter
     directory or file can never slip past their cache keys.
   - Set `dev_shell = "publish"` on `publish` and `site` (verifying
     `devShells.publish` supplies every tool those tests invoke) so media/browser
     changes to `devShells.default` do not bust their passes.
3. **Guard against missing `paths` entries**:
   - Add a unit test that parses `quest.toml` and verifies every internal Python
     and JS/MJS import and Rust `include_str!` / Cargo target reachable from
     each `paths`-scoped test is covered by that task's `paths`/`inputs` (less
     `exclude`), and asserts that repo-/directory-scanning tasks
     (`shipping-chromium`, `install-scripts`, `build`, `build-live`) cover
     every tree they scan or execute, failing loud if a new dependency escapes
     a cache key.
4. **Verify**:
   - Confirm with `quest test --explain-key` that editing one adapter only
     changes that adapter's `files` hash while leaving `shell` and unrelated
     tasks' digests unchanged.
   - Confirm `nix eval .#devShells.aarch64-darwin.default.drvPath` still succeeds.
   - Run `just check` and `just ci`.

## Hosts

- linux - live netem and build tests run on Linux

## Related

- [Bundle LiveKit and mediasoup JS dependencies in Nix](/quest/m1/nix-bundle-sfu-js.md) - applies the same fixed-output Nix `node_modules` + offline `adapters/*/build` boundary to LiveKit and mediasoup
- [Parallelize and isolate live netns test suites](/quest/m0/parallelize-and-isolate-live-tests.md) - cuts uncached wall time once cache keys are scoped
- [Streamline bench.yml workflow and drop bun install from deploy](/quest/m1/streamline-bench-workflow.md) - applies similar Nix/install hygiene to GitHub Actions
