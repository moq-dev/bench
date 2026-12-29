# [S] Fix local MoQ flake override, versioned CLI metrics, and cached JS builds

## Goal

Unblock local `--override-input moq` testing by fixing `flake.nix`'s
`kodecs-h264-encode` recursion and fixed-output JS module hash coupling,
teaching `adapters/moq-native/adapter.py` to read both legacy microsecond and
`#14762` versioned millisecond CLI `--metrics` records, and adding
content-hashed build caching to `adapters/moq-js-build` without breaking
upstream workspace links or AudioWorklet bundling.

## Plan

Decided 2026-12-28 (maintainer, `/quest-plan`):

- ✅ Land the local override, versioned CLI metrics, and JS build caching now
  as an unblocked `[S]` quest in `quest/m3/` without altering published Epoch 1
  schemas (rejected: wait for upstream telemetry issues `#13805` / `#14879`
  before fixing local overrides and JS build caching).

Implementation steps:

- **Fix `flake.nix` `kodecs-h264-encode` override recursion (`#254`) and
  override-safe JS modules**:
  - Replace the `old.buildPhase` string-replace assertion in `flake.nix` with a
    clean `buildFeatures` append (`old.buildFeatures ++ [ "kodecs-h264-encode" ]`)
    while preserving compatibility with the currently pinned `moq` revision
    (avoiding self-referential attribute recursion).
  - Unblock `--override-input moq` when the overridden checkout's `bun.lock`
    differs from the pinned `moq` revision: `adapters/voice-moq-js/package.nix`
    currently hardcodes one fixed-output `outputHash` whose derivation name
    changes with `${moq}/bun.lock`, causing `nix develop --override-input moq`
    to fail immediately on hash mismatch. Keep the pinned `flake.lock` path
    strictly fixed-output, and allow an overridden `moq` checkout whose
    `bun.lock` hash differs to either consume a `moq`-exported modules package
    (if provided) or skip rebuilding `BENCH_MOQ_MODULES` in favor of the
    overridden checkout's own installed `node_modules` (failing loud if
    missing).
  - Verify `nix develop --override-input moq git+file:///... --command true`
    succeeds cleanly against both the pinned `moq` revision and a `moq` `main`
    checkout with a newer `bun.lock`.
- **Support versioned millisecond CLI `--metrics` (`#255`)**:
  - Update `playback_start()` and `received()` in
    `adapters/moq-native/adapter.py` to detect the `#14762` versioned NDJSON
    envelope (`schema.version >= 1`, floating-point milliseconds, camelCase
    fields per upstream `rs/moq-cli/MIGRATE.md`) while retaining legacy
    microsecond fallback until the `moq` flake pin moves past `#14762`.
  - Keep strict monotonic-clock validation (`origin_ms` and frame-grid drift
    checks) intact for both schemas (`AGENTS.md` Rule 3).
- **Add content-hashed incremental caching to `adapters/moq-js-build`**:
  - Compute a deterministic build hash covering all real inputs—never relying
    solely on `BENCH_MOQ_REVISION` (which is the constant `"unpinned"` for
    local overrides): hash the exact `$BENCH_MOQ_SRC`, `$BENCH_MOQ_MODULES`,
    and `$BENCH_MOQ_LIBAV` store paths (or content hash for non-store local
    paths), all files in `adapters/<target>/`, `adapters/chromium/speaker.mjs`,
    and `adapters/moq-js-build` itself.
  - Skip rebuilding when `.tmp/<adapter>/.build-hash` matches so repeated
    `runner/build.py` calls are instant no-ops.
  - On cache miss, continue using the temporary mirrored workspace + upstream's
    `bench/browser/build.ts` (which already operates only on a `mktemp -d`
    copy, never `$BENCH_MOQ_SRC`, and owns relative `@moq/*` workspace links
    and AudioWorklet bundling) rather than maintaining a private fork of
    upstream's bundler, publishing the result atomically.
- **Validation**:
  - Add unit tests in `adapters/moq-native/test_adapter.py` covering both legacy
    microsecond and schema-v1 millisecond `import`/`play` `--metrics` payloads,
    plus `adapters/test_build.py` coverage verifying build-hash cache hits,
    invalidation when `speaker.mjs`, `moq-js-build`, or `BENCH_MOQ_SRC`
    changes (even with `BENCH_MOQ_REVISION=unpinned`), and clean rebuilds.
  - Run `just check` and `just ci`.

## Hosts

- linux - Nix flake override, MoQ CLI metrics parsing, and live `moq-js-build` tests run on Linux

## Closes

- [moq-dev/bench#254](https://github.com/moq-dev/bench/issues/254)
- [moq-dev/bench#255](https://github.com/moq-dev/bench/issues/255)

## Related

- [Retire MoQ adapter log-regex scrapers and JS monkey-patches](/quest/m3/retire-moq-adapter-hacks.md) - removes the remaining upstream-gated `Process.find()` and `.prototype` hacks once `moq#13805` and `moq#14879` land
- [Make quick a true ~5-minute diagnostic loop with cached inputs and multi-core grading](/quest/m3/fast-quick-inner-loop.md) - benefits directly from cached `moq-js-build`
- [Add static consumer JS bundle-size comparison](/quest/m4/js-bundle-size-comparison.md) - shares pinned `@moq/*` build inputs
