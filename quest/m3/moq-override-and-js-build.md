# [S] Fix local MoQ flake override, versioned CLI metrics, and cached JS builds

## Goal

Unblock local `--override-input moq` testing by fixing `flake.nix`'s
`kodecs-h264-encode` recursion, teaching `adapters/moq-native/adapter.py` to
read both legacy microsecond and `#14762` versioned millisecond CLI `--metrics`
records, and replacing `adapters/moq-js-build`'s uncached upstream-directory
copy hack with standalone content-hashed Bun bundling.

## Plan

Decided 2026-12-28 (maintainer, `/quest-plan`):

- ✅ Land the local override, versioned CLI metrics, and JS build cleanups now
  as an unblocked `[S]` quest in `quest/m3/` without altering published Epoch 1
  schemas (rejected: wait for upstream telemetry issues `#13805` / `#14879`
  before fixing local overrides and JS build caching).

Implementation steps:

- **Fix `flake.nix` `kodecs-h264-encode` override recursion (`#254`)**:
  - Replace the `old.buildPhase` string-replace assertion in `flake.nix` with a
    clean `buildFeatures` append (`old.buildFeatures ++ [ "kodecs-h264-encode" ]`)
    while preserving compatibility with the currently pinned `moq` revision
    (detecting whether `old.buildPhase` embeds feature flags without causing
    self-referential attribute recursion).
  - Verify `nix develop --override-input moq git+file:///... --command true`
    succeeds cleanly against both the pinned `moq` revision and `moq` `main`.
- **Support versioned millisecond CLI `--metrics` (`#255`)**:
  - Update `playback_start()` and `received()` in
    `adapters/moq-native/adapter.py` to detect the `#14762` versioned NDJSON
    envelope (`schema.version >= 1`, floating-point milliseconds, camelCase
    fields per upstream `rs/moq-cli/MIGRATE.md`) while retaining legacy
    microsecond fallback until the `moq` flake pin moves past `#14762`.
  - Keep strict monotonic-clock validation (`origin_ms` and frame-grid drift
    checks) intact for both schemas (`AGENTS.md` Rule 3).
- **Replace `adapters/moq-js-build` repo-copy hack with cached standalone
  bundling**:
  - Compute a content hash over the adapter's sources, `BENCH_MOQ_REVISION`,
    and pinned `@moq/*` inputs; skip rebuilding when `.tmp/<adapter>/.build-hash`
    matches so repeated `runner/build.py` calls are instant no-ops.
  - Stop mutating `$BENCH_MOQ_SRC/bench/browser/page/media.ts` and copying the
    entire upstream `bench/browser` / `test/interop/clients/js-native` tree;
    bundle `adapters/moq-js-relay/page.js` and `adapters/voice-moq-js/{page.js,agent.ts,synthesizer.ts}`
    directly against pinned `@moq/*` packages (`BENCH_MOQ_SRC` /
    `BENCH_MOQ_MODULES` / `BENCH_MOQ_LIBAV`) with atomic directory swap.
- **Validation**:
  - Add unit tests in `adapters/moq-native/test_adapter.py` covering both legacy
    microsecond and schema-v1 millisecond `import`/`play` `--metrics` payloads,
    plus `adapters/test_build.py` coverage for build-hash caching and clean
    rebuilds on input changes.
  - Run `just check` and `just ci`.

## Hosts

- linux - Nix flake override, MoQ CLI metrics parsing, and live `moq-js-build` tests run on Linux

## Closes

- [moq-dev/bench#254](https://github.com/moq-dev/bench/issues/254)
- [moq-dev/bench#255](https://github.com/moq-dev/bench/issues/255)

## Related

- [Retire MoQ adapter log-regex scrapers and JS monkey-patches](/quest/m3/retire-moq-adapter-hacks.md) - removes the remaining upstream-gated `Process.find()` and `.prototype` hacks once `moq#13805` and `moq#14879` land
- [Make quick a true ~5-minute diagnostic loop with cached inputs and multi-core grading](/quest/m3/fast-quick-inner-loop.md) - benefits directly from cached `moq-js-build`
- [Add static consumer JS bundle-size comparison](/quest/m4/js-bundle-size-comparison.md) - shares clean standalone bundling against pinned `@moq/*` packages
