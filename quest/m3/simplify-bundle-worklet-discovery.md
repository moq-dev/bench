# [XS] Simplify @moq worklet discovery in publish/bundle.py

## Goal

Simplify `?worklet` discovery in `publish/bundle.py` to a single pass across all
bundled `PACKAGES`, replace the brittle regex JS import-clause/argument parser
(`_worker_arguments`, `_worklet_bindings`) with a small syntax-safe fail-closed
check for uncaptured `new Worker(` calls, and explicitly enforce
`--external:*?worklet` on nested worklet builds.

## Plan

Decided 2027-01-01 (maintainer, `/quest-plan` from 24h PR audit of `#340`;
refined after round-1 review):

- ✅ Keep esbuild `?worklet` metafile discovery (`discover_worklets`) in a
  single pass across all bundled `PACKAGES` (eliminating the redundant
  `meta.json` re-read) and replace the brittle ~80-line regex JS import-clause
  and argument parser (`_worker_arguments`, `_worklet_bindings`)—which breaks
  on plain named imports, namespace imports, multiline imports, and JS comments
  mentioning `new Worker(`, and blanket-exempts `@moq/qmux/` files containing
  `URL.createObjectURL(new Blob`—with a minimal fail-closed check that still
  rejects uncaptured `new Worker(new URL(...))` calls in `@moq/*` inputs
  (rejected: reverting `#340` completely back to hardcoded internal source
  paths; keeping the brittle regex JS parser; dropping uncaptured-worker
  detection entirely).

Implementation steps:

- **Simplify `publish/bundle.py`**:
  - Collect `discover_worklets(metadata, root)` once inside the `PACKAGES` loop
    instead of discarding the first pass and re-reading `meta.json` for
    `@moq/watch` and `@moq/publish`. Key discovered worklets by
    `(package_name, stem)` (where `package_name` comes from
    `node_modules/@moq/<pkg>/...`) so two `@moq/*` packages exporting the same
    worklet stem inside one metafile (e.g., `@moq/watch` importing `@moq/net`)
    disambiguate cleanly rather than colliding before `measure()` renames them.
  - Keep the fail-closed non-empty worklet assertion strictly on
    `("@moq/watch", "@moq/publish")` so non-worklet packages (`hls.js`,
    `livekit-client`, and current `@moq/net`) do not fail the build.
  - Replace `_worker_arguments()` / `_worklet_bindings()` / the regex
    `assert_workers_captured()` body with a small syntax-safe fail-closed check
    (e.g., inspecting esbuild's comment-stripped output or a minimal JS
    comment/string-aware check over `@moq/*` inputs) that fails whenever a
    `new Worker(` constructor appears in an `@moq/*` module that does not
    import a discovered `?worklet` (outside explicit narrow allowlist entries
    for `@moq/qmux` inline `Blob` workers and `@moq/libav`), so upstream cannot
    silently add `new Worker(new URL('./worker.ts', import.meta.url))` and
    under-report MoQ bundle sizes.
  - Pass `--external:*?worklet` to the nested worklet `esbuild` invocation as
    well (since esbuild 0.27.2 retries resolving unresolved `?worklet` paths by
    stripping the `?worklet` suffix if not marked external) and fail closed if
    `discover_worklets(nested_metadata, root)` is non-empty or uncaptured
    workers appear.
- **Update `publish/test_bundle.py`**:
  - Retain the `test_fails_on_uncaptured_worker_url` regression fixture and add
    tests covering comments mentioning `new Worker(` (no false positive),
    plain named / namespace / multiline `?worklet` imports, path-traversal
    rejection in `_input_path()` / `discover_worklets()`, duplicate-stem
    rejection within one `@moq/*` package, cross-package stem disambiguation
    within a shared metafile, and nested `?worklet` rejection.
- Run `just check` (and verify `publish.test_bundle` inside `nix develop .#publish`).

## Required

- [Verify and cut over to Voice Epoch 4](/quest/m3/verify-voice-epoch-4.md) - freezes publisher inputs (`publish/**`) until the rehearsed Epoch 4 cutover completes

## Related

- [Fix macOS publish support, flake publish guard, Worker range/HEAD, and cache scopes](/quest/m3/fix-publish-macos-worker-and-cache-scopes.md) - sibling publish hardening quest whose `bundle.py` bullet this quest replaces
- [Verify Epoch 2 HLS, QMux WebSocket, latency budgets, and TCP bufferbloat](/quest/m4/verify-epoch-2-hls-ws-and-bundle.md) - consumes `bundle-sizes.json` in the Epoch 2 site build
