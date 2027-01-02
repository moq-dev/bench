# [S] Eliminate redundant Astro builds, FFmpeg renders, and brotli-11 re-bundling in site PR tests

## Goal

Cut `site` PR-tier CPU burn by 70–85% (~12–18 CPU-hours/week across 96/145 PRs
currently triggering `site`) by eliminating redundant cold `bun astro build`
subprocesses from PR-tier `site` tests without dropping `BENCH_PUBLIC` or
rendered-page coverage, caching `publish/bundle.py` (`esbuild` + `brotli
--quality=11`) via `runner/build_cache.py`, and caching deterministic synthetic
FFmpeg clips used by `site/test/run`.

## Plan

Decided 2027-01-01 (agent, `/quest-plan` from 7-day ClickHouse telemetry audit):

- ✅ Keep `site` PR-tier running `site/scripts/install`, one full `bun run build`,
  `bun run check`, fast in-process `bun test` (including direct `runs()` checks
  for `BENCH_PUBLIC` synthetic and unknown-schema refusals, and `runs()`
  returning `[]` on an empty store), and one real `BENCH_PUBLIC=1` Astro
  rejection smoke test, while moving the remaining 14 cold multi-epoch and
  single-suite Astro build assertions (`data.test.ts:162-205, 240-241,
  296-303`, `pages.test.ts:178, 452`) into a dedicated `site-compat`
  `gate`-tier task (`site/test/compat.test.ts`) rather than dropping their
  rendered-HTML, canonical-link, and `noindex` assertions.
- ✅ Cache `publish/bundle.py` (`bundle-sizes.json`) via `runner/build_cache.py`
  keyed on Nix store paths (`BENCH_MOQ_SRC`, `BENCH_MOQ_MODULES`,
  `BENCH_MOQ_LIBAV`, `BENCH_LIVEKIT_CLIENT`, `BENCH_HLS_JS`, `esbuild`,
  `brotli`), `BENCH_MOQ_REVISION`, and `publish/bundle.py` itself — and bypass
  the cache whenever `--no-cache` or `BENCH_PUBLIC=1` is set OR any input path
  lies outside `/nix/store` (preventing stale results on mutable local
  `--override-input moq` checkouts).
- ✅ Cache `publish/synthetic.py`'s deterministic `clip(seconds)` FFmpeg
  `libx264` outputs in `$BENCH_CACHE_DIR/synthetic-clips` via
  `runner/build_cache.py` (keyed on FFmpeg store path, `seconds`, and
  `drawtext` arguments), so `site/test/run` and `publish.test_publish` reuse
  cached real MP4 bytes without re-encoding H.264 video on every run.

Implementation steps:

- **Cache `publish/bundle.py` via `runner/build_cache.py`**:
  - In `publish/bundle.py`, add content-addressed caching under
    `$BENCH_CACHE_DIR/bundle-sizes` keyed on the `/nix/store` paths of
    `BENCH_MOQ_SRC`, `BENCH_MOQ_MODULES`, `BENCH_MOQ_LIBAV`,
    `BENCH_LIVEKIT_CLIENT`, `BENCH_HLS_JS`, `esbuild`, and `brotli`, plus
    `BENCH_MOQ_REVISION` and `publish/bundle.py`.
  - Bypass the cache unconditionally when `--no-cache` or `BENCH_PUBLIC=1` is
    set, or when any of the five `BENCH_*` input paths is not under
    `/nix/store` (preserving exact fresh measurement for local checkout
    overrides and public CI builds).
  - Keep `publish/test_bundle.py` testing uncached bundling (`--no-cache`) plus
    explicit tests for cache hit, revision-change invalidation, and non-store
    bypass.
- **Cache synthetic FFmpeg `libx264` clips**:
  - In `publish/synthetic.py`, cache `clip(seconds)` under
    `$BENCH_CACHE_DIR/synthetic-clips` via `runner/build_cache.py` (keyed on
    the resolved `ffmpeg` binary identity, `seconds`, and filter args) so
    `site/test/run`, `just site`, and `publish.test_publish` share identical
    deterministic MP4 bytes across invocations and worktrees without repeated
    `libx264` encoding.
- **Split cold multi-build Astro matrix out of PR-tier `site` into `site-compat`**:
  - In `site/test/data.test.ts`, test `runs()` (`site/src/lib/data.ts:313`)
    directly in-process for `unknown` schema and `synthetic` under
    `BENCH_PUBLIC=1` (refusals) and `empty` under `BENCH_PUBLIC=1` (returns
    `[]`), and keep one real `BENCH_PUBLIC=1` Astro build rejection smoke test
    in `data.test.ts`.
  - Move the multi-epoch retained-site and single-suite rendered-HTML Astro
    build tests (`data.test.ts:162-205, 237-277, 281-306` — video-only,
    Voice-only, empty, retained-A/V, `retained(1)`, `retained(3)`, `grown`,
    `reaches`, `beyond`, Epoch 4 placement — and `pages.test.ts:178, 452`)
    verbatim into `site/test/compat.test.ts` so every canonical-link,
    `noindex`, and page assertion stays enforced.
  - Add `[tests.site-compat]` (`tier = "gate"`, `dev_shell = "publish"`) in
    `quest.toml` running `site/test/compat.test.ts` (sharing a warmed Vite
    cache directory across builds where safe), and update `site/test/run` to
    run all non-`compat` tests in PR tier.
- Update `test_cache.py` and verify `just check` and `just ci`.

## Waiting

- Maintainer: After `/quest/m3/accelerate-publish-bundle-synthetic-and-site-tests.md` lands (which parallelizes `publish/bundle.py` to ~2.5 s, removes FFmpeg `clip(seconds)` from `publish/synthetic.py`, and replaces the 16 cold 300-page Astro builds in `site/test/` with in-process + micro-fixture tests), should this quest be dropped or re-scoped onto any remaining measured gap?
  - Drop this quest once post-fix `site` and `bundle` PR runs are fast without disk caches or a `site-compat` gate split (Recommended) - avoids adding imperative disk-cache layers or moving compat coverage out of PR tier
  - Re-scope this quest to add only the specific caching or tiering still justified by post-fix `quest gate` measurements - keeps the option open if a measured bottleneck remains after the root-cause fixes land

## Required

- [Verify and cut over to Voice Epoch 4](/quest/m3/verify-voice-epoch-4.md) - freezes publisher (`publish/**`) and cache inputs until the rehearsed Epoch 4 cutover completes
- [Accelerate publish bundle, synthetic fixtures, publisher I/O, and site PR tests toward hardware limits](/quest/m3/accelerate-publish-bundle-synthetic-and-site-tests.md) - fixes `bundle.py`, removes FFmpeg from `synthetic.py`, and shrinks `site/test/` at the root first so this quest can be dropped or re-scoped on post-fix measurements

## Related

- [Decouple A/V and Voice cache scopes and eliminate redundant pre-push runs](/quest/m9/decouple-suite-cache-scopes-and-drop-all-from-ci.md) - narrows `site` and `publish` `quest.toml` triggers so unrelated `runner/test_*.py` edits stop triggering `site`
- [Fix macOS publish support, flake publish guard, Worker range/HEAD, and cache scopes](/quest/m3/fix-publish-macos-worker-and-cache-scopes.md) - sibling `site/test/run` and `publish/` improvements
- [Simplify @moq worklet discovery in publish/bundle.py](/quest/m3/simplify-bundle-worklet-discovery.md) - sibling edits to `publish/bundle.py`
