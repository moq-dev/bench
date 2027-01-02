# [XS] Share moq-js-build artifacts across worktrees via runner/build_cache.py

## Goal

Stop rebuilding `@moq` browser and Bun Voice agent bundles from scratch in every
fresh agent worktree by routing `adapters/moq-js-build` through the shared
content-addressed `runner/build_cache.py` cache (`$BENCH_CACHE_DIR`), matching
`adapters/compile.py` and `site/scripts/install` and saving ~5–8 CPU-hours/week
across parallel worktrees.

## Plan

Decided 2027-01-01 (agent, `/quest-plan` from 7-day ClickHouse telemetry audit):

- ✅ Route `adapters/moq-js-build` through `runner/build_cache.py`
  (`$BENCH_CACHE_DIR/moq-js`) instead of keeping `.tmp/$1` private to each
  checkout, while preserving the existing `.tmp/{moq-js-relay,voice-moq-js}`
  output path as an atomic symlink to the read-only cache entry (exact same
  contract as `adapters/compile.py` and `site/scripts/install`).
- ✅ Keep full support for local `--override-input moq path:../moq` overrides by
  retaining `adapters/moq-js-build`'s existing content-hash fallback for
  non-`/nix/store` `BENCH_MOQ_SRC`, `BENCH_MOQ_MODULES`, and `BENCH_MOQ_LIBAV`
  paths, and respecting `BENCH_CACHE_DIR` so `adapters/test_build.py` stays
  isolated in its temporary directory.

Implementation steps:

- Refactor `adapters/moq-js-build` (or invoke a small Python helper calling
  `runner.build_cache.cached("moq-js", identify, Path(".tmp") / target, build)`)
  so the computed hash covers:
  - target name (`moq-js-relay` or `voice-moq-js`), `BENCH_MOQ_REVISION`,
    `bun --revision`
  - `/nix/store` paths verbatim (or content hashes for overridden checkouts)
    for `BENCH_MOQ_SRC`, `BENCH_MOQ_MODULES`, and `BENCH_MOQ_LIBAV`
  - repo-relative contents of `adapters/$1` (excluding `__pycache__`),
    `adapters/chromium/speaker.mjs`, `adapters/moq-js-build`, and
    `runner/build_cache.py`
- Publish the built directory atomically under `$BENCH_CACHE_DIR/moq-js/<hash>/$1`
  with read-only permissions and replace `.tmp/$1` atomically with a symlink to
  that cache entry (handling upgrades from an existing non-symlink `.tmp/$1`
  directory cleanly).
- Update `adapters/test_build.py` to set an isolated `BENCH_CACHE_DIR` in `Cache`
  and add a cross-worktree test proving a second checkout reuses the first
  checkout's cached build with zero Bun invocations.
- Update `quest.toml` path entries if `runner/build_cache.py` becomes a runtime
  input of `adapters/moq-js-build`, and verify `test_cache.py`, `just check`,
  and `just ci`.

## Waiting

- Maintainer: After `/quest/m3/eliminate-live-adapter-sleeps-and-ram-bloat.md` lands (replacing `adapters/moq-js-build`'s `node_modules` deep copy with symlinks), should cross-worktree caching via `runner/build_cache.py` still be added or dropped?
  - Drop this quest if symlinked `moq-js-build` is already fast enough without cross-worktree cache machinery (Recommended) - avoids imperative read-only cache symlinks and lock complexity
  - Keep this quest and add `$BENCH_CACHE_DIR/moq-js` cross-worktree caching on top of symlinked `moq-js-build` - eliminates remaining per-worktree Bun bundle compiles across parallel agent worktrees

## Hosts

- linux - exercises `build-live` and `voice-moq-js` against the symlinked cache entry

## Required

- [Verify and cut over to Voice Epoch 4](/quest/m3/verify-voice-epoch-4.md) - freezes MoQ JS capture build inputs and `quest.toml` until the rehearsed Epoch 4 cutover completes
- [Eliminate blind adapter sleeps, uncompressed live-test durations, and 41.6 GiB Chromium RAM bloat](/quest/m3/eliminate-live-adapter-sleeps-and-ram-bloat.md) - fix `adapters/moq-js-build` `node_modules` deep-copying first before evaluating cross-worktree caching

## Related

- [Decouple A/V and Voice cache scopes and eliminate redundant pre-push runs](/quest/m9/decouple-suite-cache-scopes-and-drop-all-from-ci.md) - sibling build & test cache efficiency work
