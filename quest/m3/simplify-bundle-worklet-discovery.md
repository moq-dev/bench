# [XS] Simplify @moq worklet discovery in publish/bundle.py

## Goal

Keep esbuild `?worklet` metafile discovery in `publish/bundle.py` while fixing
its silent omission of `@moq/net` worklets and deleting the brittle regex JS
worker scanner (`_worker_arguments`, `_worklet_bindings`,
`assert_workers_captured`, and the unused nested-worklet re-scan) introduced in
PR `#340`.

## Plan

Decided 2027-01-01 (maintainer, `/quest-plan` from 24h PR audit of `#340`):

- ✅ Keep esbuild `?worklet` metafile discovery (`discover_worklets`), collect
  discovered worklets across all bundled `PACKAGES` (including `@moq/net`), and
  delete the ~80-line regex JS worker parser (`_worker_arguments`,
  `_worklet_bindings`, `assert_workers_captured`) that breaks on plain named
  imports, namespace imports, multiline imports, and JS comments mentioning
  `new Worker(`, and blanket-exempts `@moq/qmux/` files containing
  `URL.createObjectURL(new Blob` (rejected: reverting `#340` completely back to
  hardcoded internal source paths; keeping and patching the custom regex JS
  parser in Python).

Implementation steps:

- **Simplify `publish/bundle.py`**:
  - Delete `_worker_arguments()`, `_worklet_bindings()`,
    `assert_workers_captured()`, and the now-unused `re` import.
  - Collect `discover_worklets(metadata, root)` directly during the `PACKAGES`
    loop (instead of running it once, discarding the result, and re-reading
    `meta.json` only for `@moq/watch` and `@moq/publish`) so any `?worklet`
    imported by `@moq/net` or another `@moq/*` package is bundled and disclosed
    in `lazy_assets` rather than silently dropped.
  - Keep the fail-closed non-empty worklet assertion strictly on
    `("@moq/watch", "@moq/publish")` so non-worklet packages (`hls.js`,
    `livekit-client`, and current `@moq/net`) do not fail the build.
  - Remove the dead `nested_metadata` / `nested_worklets` check after bundling
    each worklet (esbuild is invoked without `--external:*?worklet` there, so
    any nested external worklet already fails esbuild directly).
- **Update `publish/test_bundle.py`**:
  - Remove the `assert_workers_captured` test.
  - Keep and extend `WorkletDiscovery` tests to cover resolving `?worklet`
    imports, path-traversal rejection in `_input_path()` /
    `discover_worklets()`, duplicate-stem rejection within one package,
    unresolvable `?worklet` rejection, and `@moq/net` worklet collection with
    cross-package stem disambiguation.
- Run `just check` (and verify `publish.test_bundle` inside `nix develop .#publish`).

## Related

- [Fix macOS publish support, flake publish guard, Worker range/HEAD, and cache scopes](/quest/m3/fix-publish-macos-worker-and-cache-scopes.md) - sibling publish hardening quest whose `bundle.py` bullet this quest replaces
- [Verify Epoch 2 HLS, QMux WebSocket, latency budgets, and TCP bufferbloat](/quest/m4/verify-epoch-2-hls-ws-and-bundle.md) - consumes `bundle-sizes.json` in the Epoch 2 site build
