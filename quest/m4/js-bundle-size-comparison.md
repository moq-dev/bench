# [S] Add static consumer JS bundle-size comparison

## Goal

Add a deterministic, offline build-time `esbuild` measurement comparing raw
minified, gzip, and Brotli consumer bundle sizes for Nix-pinned `@moq/net`,
`@moq/watch`, `@moq/publish`, `hls.js`, and `livekit-client` (with explicit
disclosure of lazy-loaded chunks such as `@moq/libav`), published outside the
per-seed A/V cell schema and rendered as neutral numbers on `bench.moq.dev`.

## Plan

Decided 2026-12-27 (maintainer, `/quest-import` for
[moq-dev/bench#228](https://github.com/moq-dev/bench/issues/228)):

- ✅ Include the optional consumer JS bundle-size comparison as a separate
  independent `[S]` quest in `quest/m4/` (gated on
  `/quest/m1/site-and-schedule.md` to respect the pre-launch site freeze),
  measuring raw/gzip/Brotli sizes with `esbuild` over Nix-pinned inputs
  (`@moq/net`, `@moq/watch`, `@moq/publish`, `hls.js`, `livekit-client`),
  explicitly disclosing lazy-loaded chunks (e.g. `@moq/libav`), and rendering
  neutral numbers (`AGENTS.md` Rule 7) outside the per-seed A/V cell schema
  (rejected: drop bundle-size tracking from `moq-dev/bench`).

Implementation steps:

- **Pin build inputs offline in `flake.nix`** (`quest.toml`):
  - Consume `@moq/net`, `@moq/watch`, `@moq/publish`, and `@moq/libav` from the
    already-pinned `BENCH_MOQ_SRC` / `BENCH_MOQ_MODULES` / `BENCH_MOQ_LIBAV`
    inputs, `livekit-client` from the pinned `adapters/webrtc-livekit-sfu/`
    dependency (or `BENCH_LIVEKIT_CLIENT`), and `hls.js` from a fixed-output
    Nix package (shared with
    [Add LL-HLS and classic HLS playback arms](/quest/m4/hls-and-ll-hls-arms.md)).
  - Pin `esbuild` in `flake.nix` (`devShells.default` and `devShells.publish`
    if built during site publishing) so measurement is 100% offline and
    reproducible across runs with fixed compression settings (e.g. gzip level
    9, Brotli quality 11).
- **Define fair consumer entrypoints & lazy-chunk accounting**:
  - Create minimal, realistic ESM consumer entrypoints for each package
    (`@moq/net` connection setup, `@moq/watch` player mount, `@moq/publish`
    broadcast publish, `hls.js` `Hls` player mount, `livekit-client` `Room`
    connect/subscribe) so tree-shaking reflects real browser usage rather than
    dead-code elimination to an empty bundle.
  - Run `esbuild --bundle --minify --format=esm --splitting` (plus single-entry
    metafile analysis) to record:
    - Initial entry bundle bytes: raw minified, gzip, and Brotli.
    - Explicit list and sizes (raw, gzip, Brotli) of every lazy-loaded or
      out-of-band asset/chunk (including `@moq/libav` JS/WASM payloads and
      AudioWorklet modules) so nothing is hidden off the headline row.
    - Exact pinned package versions / git SHA (`BENCH_MOQ_REVISION` for
      `@moq/*`, package `version` for `hls.js` and `livekit-client`), `esbuild`
      version, and entrypoint source hash.
- **Keep schema separate and render neutral numbers** (`AGENTS.md` Rules 6–7):
  - Emit a standalone static JSON report (e.g. `bundle-sizes.json`) generated
    during build/publish, kept completely separate from the per-seed A/V
    `run.json` cell schema so media grading schemas and Epoch 1 artifacts stay
    untouched.
  - Render a neutral comparison table on `bench.moq.dev` (e.g. on the Method &
    Data page or a dedicated static section) showing raw, gzip, and Brotli
    bytes alongside disclosed lazy-loaded chunks and pinned versions—no heat
    shading, no composite score, and no winner badges (`AGENTS.md` Rule 7).
  - Include machine-readable summary output in the static report artifacts so
    `moq-dev/moq` adoption docs can cite verified, reproducible numbers.
- **Tests & validation**:
  - Add unit tests verifying deterministic output across repeated runs,
    non-empty real bundles for all 5 packages, mandatory disclosure of lazy
    chunks (`@moq/libav`), exact version/SHA pinning, and site rendering with
    zero heat-shading/verdict classes.
  - Register new paths/tests in `quest.toml` (`test_cache.py`) and run
    `just check` and `just ci`.

## Required

- [Publish the first A/V run and launch bench.moq.dev](/quest/m1/site-and-schedule.md) - respects the pre-launch site freeze until first public publication (`2027-01-05`)

## Related

- [moq-dev/bench#228](https://github.com/moq-dev/bench/issues/228) - parent issue tracking Epoch 2 HLS, QMux WebSocket, and JS bundle-size additions
- [Add LL-HLS and classic HLS playback arms](/quest/m4/hls-and-ll-hls-arms.md) - shares the Nix-pinned `hls.js` input
- [Verify Epoch 2 HLS, QMux WebSocket, and JS bundle-size reports](/quest/m4/verify-epoch-2-hls-ws-and-bundle.md) - end-to-end Epoch 2 rehearsal closing `#228`
