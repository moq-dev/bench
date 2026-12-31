# [XS] Discover @moq worklets and workers from esbuild metadata in publish/bundle.py

## Goal

Replace the hardcoded internal `@moq/*/src/...` worklet and worker file paths
in `publish/bundle.py` with discovery from esbuild's bundling metadata so
upstream internal file moves inside `moq-dev/moq` JS packages do not break
`BENCH_BUNDLE_REQUIRED=1` site builds while still disclosing every lazy worklet
and worker asset alongside `@moq/libav` WASM (`AGENTS.md` Rule 6).

## Plan

Decided 2026-12-30 (maintainer, `/quest-plan` from 2026-12-31 24h PR audit):

- ✅ Replace the hardcoded `src/audio/render-worklet.ts`,
  `src/audio/capture-worklet.ts`, and `src/video/capture-worker.ts` paths in
  `publish/bundle.py` with esbuild metafile-driven resolution so `moq` pin
  bumps stay resilient and newly added worklets/workers are disclosed
  automatically (rejected: keep hardcoded internal source paths).

Implementation steps:

- **Discover `?worklet` / worker imports from esbuild's metafile**:
  - In `publish/bundle.py`, inspect each bundled `@moq/*` entrypoint's
    `meta.json` (`inputs` / `imports`) for external `?worklet` (and worker
    specifier, e.g. `?worker` or `new Worker(new URL(...))`) references and
    resolve each relative specifier against its importing file inside the
    staged `node_modules/@moq/*` tree.
  - Bundle and compress (raw, gzip level 9, Brotli quality 11) every discovered
    worklet/worker deterministically, sorted by canonical asset name, and
    fail loud if an external worklet/worker specifier cannot be resolved on
    disk or if `@moq/watch` / `@moq/publish` yield zero worklet/worker assets
    (preventing silent omission).
  - Preserve `@moq/libav` `.mjs`/`.wasm` disclosure and the existing
    `bundle-sizes.json` `format: 1` schema so `site/` consumes the output
    unchanged.
- **Tests & validation**:
  - Extend `publish/test_bundle.py` to assert that discovered `worklet/` (and
    worker) assets appear deterministically in `lazy_assets` with positive raw,
    gzip, and Brotli sizes, and add a unit test verifying resolution fails
    closed on an unresolvable `?worklet` import.
  - Run `just check` and `just ci`.

## Related

- [Verify Epoch 2 HLS, QMux WebSocket, latency budgets, and TCP bufferbloat](/quest/m4/verify-epoch-2-hls-ws-and-bundle.md) - exercises `bundle-sizes.json` in the Epoch 2 site build
