# [XS] Discover @moq worklets from esbuild metadata in publish/bundle.py

## Goal

Replace the hardcoded internal `@moq/*/src/...` worklet and worker file paths
in `publish/bundle.py` with discovery from esbuild's `?worklet` metafile
imports (paired with a fail-closed check against uncaptured `new Worker(`
calls in `@moq/*` sources) so upstream internal file moves inside
`moq-dev/moq` JS packages do not break `BENCH_BUNDLE_REQUIRED=1` site builds
while still disclosing every lazy worklet/worker asset alongside `@moq/libav`
WASM (`AGENTS.md` Rule 6).

## Plan

Decided 2026-12-31 (maintainer, `/quest-plan` from 2026-12-31 UTC 24h PR audit):

- ✅ Replace the hardcoded `src/audio/render-worklet.ts`,
  `src/audio/capture-worklet.ts`, and `src/video/capture-worker.ts` paths in
  `publish/bundle.py` with esbuild `?worklet` metafile resolution (plus a
  fail-closed check for uncaptured `new Worker(` calls) so `moq` pin bumps stay
  resilient and newly added worklets are disclosed automatically (rejected:
  keep hardcoded internal source paths).

Implementation steps:

- **Discover `?worklet` imports from esbuild's metafile**:
  - In `publish/bundle.py`, inspect each bundled `@moq/*` entrypoint's
    `meta.json` (`inputs` / `imports`) for external `*?worklet` references
    (produced by `--external:*?worklet`) and resolve each relative specifier
    against its importing file inside the staged `node_modules/@moq/*` tree.
  - Bundle and compress (raw, gzip level 9, Brotli quality 11) every discovered
    worklet deterministically, sorted by canonical asset name, and fail loud if
    an external `?worklet` specifier cannot be resolved on disk or if
    `@moq/watch` / `@moq/publish` yield zero worklet assets.
  - Because esbuild's metafile does not record `new Worker(new URL(...))`
    expressions as external imports, scan the bundled `@moq/*` input source
    files listed in `meta.json` and fail loud if any `new Worker(` call does
    not consume a discovered `?worklet` import — ensuring upstream cannot
    silently switch a worker off `?worklet` and disappear from `lazy_assets`.
  - Preserve `@moq/libav` `.mjs`/`.wasm` disclosure and the existing
    `bundle-sizes.json` `format: 1` schema so `site/` consumes the output
    unchanged.
- **Tests & validation**:
  - Extend `publish/test_bundle.py` to assert that discovered `worklet/` assets
    appear deterministically in `lazy_assets` with positive raw, gzip, and
    Brotli sizes, and add unit tests verifying resolution fails closed on both
    an unresolvable `?worklet` import and an uncaptured `new Worker(new URL(...))`
    expression.
  - Run `just check` and `just ci`.

## Related

- [Verify Epoch 2 HLS, QMux WebSocket, latency budgets, and TCP bufferbloat](/quest/m4/verify-epoch-2-hls-ws-and-bundle.md) - exercises `bundle-sizes.json` in the Epoch 2 site build
