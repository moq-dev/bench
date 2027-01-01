# [S] Eliminate redundant Astro builds, FFmpeg renders, and brotli-11 re-bundling in site PR tests

## Goal

Cut `site` PR-tier CPU burn by 70–85% (~12–18 CPU-hours/week across 96/145 PRs
currently triggering `site`) by replacing redundant cold `bun astro build`
subprocesses in `site/test/` with in-process checks and a scoped `site-compat`
gate task, caching `publish/bundle.py` (`esbuild` + `brotli --quality=11`) via
`runner/build_cache.py`, and caching deterministic synthetic fixtures used by
`site/test/run`.

## Plan

Decided 2027-01-01 (agent, `/quest-plan` from 7-day ClickHouse telemetry audit):

- ✅ Keep `site` PR-tier running `site/scripts/install`, one full `bun run build`,
  `bun run check`, and fast in-process `bun test` (preserving full Astro build,
  TypeScript, link, and page-rendering coverage on every site PR), while
  eliminating the 15 additional cold `bun astro build` subprocesses spawned
  inside `site/test/data.test.ts` (13 calls) and `site/test/pages.test.ts` (2 calls).
- ✅ Test schema/public/empty rejection cases (`data.test.ts:292-297`) directly
  in-process against `load()`/`parse()` instead of spawning 6 cold Astro/Vite
  processes, and move the multi-epoch retained-site Astro build matrix
  (`retained(1)`, `retained(3)`, `grown`, `reaches`, `beyond`, Epoch 2/4 preview
  builds) into a dedicated `site-compat` `gate`-tier task sharing a warmed Vite
  cache (so PR-tier `just check` stays fast while pre-push `just ci` still proves
  multi-epoch static HTML rendering).
- ✅ Cache `publish/bundle.py` (`bundle-sizes.json`) via `runner/build_cache.py`
  keyed on Nix store paths (`BENCH_MOQ_SRC`, `BENCH_MOQ_MODULES`,
  `BENCH_MOQ_LIBAV`, `BENCH_LIVEKIT_CLIENT`, `BENCH_HLS_JS`, `esbuild`, `brotli`)
  and `publish/bundle.py`, with a `--no-cache` flag used by `publish.test_bundle`
  and `BENCH_PUBLIC=1` CI site builds so production builds always measure fresh.
- ✅ Cache the deterministic `publish synthetic` output (or its FFmpeg `libx264`
  `drawtext` clips) in `$BENCH_CACHE_DIR` via `runner/build_cache.py` when run
  by `site/test/run` (leaving `just site` generating full playable clips).

Implementation steps:

- **Cache `publish/bundle.py` via `runner/build_cache.py`**:
  - In `publish/bundle.py`, add optional content-addressed caching under
    `$BENCH_CACHE_DIR/bundle-sizes` keyed on the resolved Nix store input paths,
    `esbuild --version`, `brotli --version`, and `publish/bundle.py` itself,
    bypassed when `--no-cache` or `BENCH_PUBLIC=1` is set.
  - Keep `publish/test_bundle.py` testing fresh uncached bundling (`--no-cache`)
    plus one cache-hit / invalidation assertion.
- **Cache synthetic test data & clips for `site/test/run`**:
  - Cache `publish/synthetic.py`'s `clip(seconds)` FFmpeg `libx264` outputs in
    `$BENCH_CACHE_DIR/synthetic-clips` (keyed on FFmpeg store path + `seconds` +
    `drawtext` args) or add a `--fast-clips` test flag used only by `site/test/run`
    (never by `just site` or `publish/test_publish.py`) so `site/test/run` does
    not re-encode H.264 video with `libx264` on every invocation.
- **Eliminate 15 cold `bun astro build` spawns from PR-tier `site` tests**:
  - In `site/test/data.test.ts:291-298`, convert the `unknown` schema, `synthetic`
    with `BENCH_PUBLIC=1`, `empty` with `BENCH_PUBLIC=1`, and single-suite
    validation checks to direct in-process unit tests on `load()`/`parse()`
    (keeping one end-to-end `BENCH_PUBLIC=1` build rejection smoke if needed).
  - Split the multi-epoch retained-site Astro build tests (`data.test.ts:169-250`,
    `pages.test.ts:105,388`) into `site/test/compat.test.ts` run under a new
    `[tests.site-compat]` `tier = "gate"` task in `quest.toml` (`dev_shell = "publish"`),
    reusing a shared Astro/Vite cache directory in `site/test/fixture.ts` where
    safe rather than creating fresh `.astro/vite-*` directories per invocation.
  - Update `site/test/run` to exclude `compat.test.ts` (running it only via
    `site-compat`), and narrow `[tests.site]`'s `paths` in `quest.toml` alongside
    `test_cache.py`.
- Verify `python3 -m unittest -v test_cache`, `just check`, and `just ci`.

## Related

- [Decouple A/V and Voice cache scopes, drop `--all` from `just ci`, and run debug Cargo unit tests](/quest/m3/decouple-suite-cache-scopes-and-drop-all-from-ci.md) - narrows `site` and `publish` `quest.toml` triggers so unrelated `runner/test_*.py` edits stop triggering `site`
- [Fix macOS publish support, flake publish guard, Worker range/HEAD, and cache scopes](/quest/m3/fix-publish-macos-worker-and-cache-scopes.md) - sibling `site/test/run` and `publish/` improvements
