# [S] Share site node_modules, adapter builds, and prefetch lock across worktrees

## Goal

Eliminate ~630 MiB–1.2 GiB of duplicated per-worktree disk bloat (`site/node_modules`
504 MiB, `.tmp/` adapter builds ~125 MiB, `.tmp/site-data` 137 MiB), cut
redundant sequential `astro build` invocations in `site/test/run` from 10 down
to 8 and parallelize the independent `data.test.ts` builds, and decouple
`just prefetch` from the host-wide capture lock `/tmp/moq-bench.lock`.

## Plan

Grounded in workspace disk measurements and 7-day ClickHouse telemetry
(2026-12-28 audit):
- Active worktrees grow from **3.4 MiB** fresh to **548 MiB–1.2 GiB**
  (`site/node_modules` = **504 MiB per worktree**; `.tmp/` = up to **637 MiB**
  including `site-data` 137 MiB, `voice-moq-native` 48 MiB, `voice-moq-js` 48
  MiB, `voice-webrtc-pion` 16 MiB, `voice-websocket-tcp` 11 MiB).
- `site/test/run` runs `bun install --cwd site --frozen-lockfile`, generates
  137 MiB of synthetic data, runs `bun run build` (Astro build #1), then `bun
  test` spawns **9 more sequential full `bun astro build` subprocesses** (8 in
  `site/test/data.test.ts`, 1 in `site/test/pages.test.ts`)—**235 runs/wk**,
  p50 26.9 s, p95 65.5 s, p95 wait **157.6 s**, p95 RAM **1.56 GiB**.
- `runner/prefetch.py:35` acquires `host.exclusive()` (`/tmp/moq-bench.lock`),
  causing concurrent `just prefetch` and capture runs across worktrees to fail
  immediately with `BlockingIOError`.

Settled decisions (2026-12-28, agent audit & review round 1):

- ✅ Cache `site/node_modules` by `site/bun.lock` + platform hash under
  `$BENCH_CACHE_DIR/site-modules/<hash>/node_modules` (populated once atomically
  under a per-hash `flock` and symlinked into `site/node_modules`) rather than
  maintaining a 3-platform Nix fixed-output derivation for fast-moving
  Astro/Wrangler/Biome Dependabot bumps (rejected: Nix FOD in `flake.nix` with
  per-arch hashes; per-worktree `bun install` copies). Keep CI
  (`.github/workflows/bench.yml`) untouched on its fresh ephemeral runner.
- ✅ Share content-hashed adapter build outputs (`voice-webrtc-pion`,
  `voice-websocket-tcp`, `voice-moq-native`, `webrtc-mediasoup-sfu.js`) under
  `$BENCH_CACHE_DIR/builds/<adapter>-<hash>` with atomic rename + per-hash
  `flock`, linking/copying into `.tmp/` so concurrent worktrees reuse compiled
  artifacts instead of rebuilding ~125 MiB per worktree (coordinating cleanly
  with `/quest/m3/moq-override-and-js-build.md` for `moq-js-relay` and
  `voice-moq-js`).
- ✅ Remove the 2 redundant second failure-only `astro build` subprocesses in
  `site/test/data.test.ts` (keeping 1 end-to-end `astro build` non-zero-exit
  check for unknown schema and 1 for `BENCH_PUBLIC=1` synthetic rejection,
  bringing total builds from 10 to **8**: 1 in `site/test/run`, 6 in
  `data.test.ts`, 1 in `pages.test.ts`) and run the 6 independent `data.test.ts`
  builds concurrently via `Promise.all` (rejected: keep 10 sequential `astro
  build` invocations; drop end-to-end build coverage).
- ✅ Give `runner/prefetch.py` its own cache lock (`<cache>/.prefetch.lock`)
  instead of holding `/tmp/moq-bench.lock` (`host.exclusive()`), so downloading
  pinned inputs never collides with captures (rejected: keep `host.exclusive()`
  in `runner/prefetch.py`).

Implementation steps:

- **Share lockfile-hashed `site/node_modules` across worktrees**:
  - Update `.gitignore` entry `node_modules/` → `node_modules` (without trailing
    slash) so a symlinked `site/node_modules` is ignored by `git status`.
  - Add a small helper script (e.g., `site/scripts/install.sh` or inline helper
    shared by `site/test/run` and `justfile`'s `site` recipe) that computes a
    key from `uname -s`, `uname -m`, `bun --version`, and `sha256sum
    site/package.json site/bun.lock`, populates
    `${BENCH_CACHE_DIR:-$HOME/.cache/moq-bench}/site-modules/<key>/node_modules`
    atomically under a `flock` if absent (running `bun install --frozen-lockfile`
    in a temp dir and renaming into place), and symlinks `site/node_modules` to
    that shared directory when `site/node_modules` is not already an explicit
    real directory (preserving CI's `bun install --cwd site --frozen-lockfile`
    behavior when `CI=true` or when a user explicitly ran `bun install`).
  - Verify `astro build`, `biome ci`, `tsc`, `bun test` (including
    `site/test/worker.test.ts` `wrangler dev`), and `Refuse links in the built
    site` (`find site/dist ! -type f ! -type d`) all pass cleanly with symlinked
    `site/node_modules`.
  - Update `justfile` `site` recipe to clean up temporary synthetic data (or use
    a temp dir when `BENCH_DATA` is unset) instead of leaving 137 MiB
    `.tmp/site-data` behind in every worktree.
- **Cut redundant sequential `astro build`s in `site/test/`**:
  - In `site/test/data.test.ts`:
    - Keep one end-to-end `astro build` check for unknown schema failure and one
      for `BENCH_PUBLIC=1` synthetic rejection (removing the redundant second
      subprocess in each of those two tests, which is already covered by unit
      tests on `load()`/`parse()`), leaving 6 `build()` calls in `data.test.ts`
      (8 total across `site/test/run`).
    - Run the 6 independent `data.test.ts` `build()` calls concurrently via
      `Promise.all` (capped if needed to avoid CPU spikes), since
      `fixture.ts:build()` already isolates each build in its own
      `mkdtempSync(join(site, ".astro/test-"))` directory.
- **Share content-hashed adapter build artifacts across worktrees**:
  - Update `adapters/voice-webrtc-pion/build`,
    `adapters/voice-websocket-tcp/build`, `adapters/voice-moq-native/build`, and
    `adapters/webrtc-mediasoup-sfu/build` to hash their exact source/lock/tool
    inputs (including Go/Rust/esbuild store paths from the active dev shell),
    build once into `${BENCH_CACHE_DIR:-$HOME/.cache/moq-bench}/builds/` under a
    per-hash `flock` with atomic rename, and atomically symlink/hardlink
    `.tmp/<artifact>` into the worktree.
  - Keep `adapters/test_build.py` and `runner/test_build.py` passing (verifying
    cache hit, invalidation on source edit, and zero compiler execution during
    captures).
- **Decouple `runner/prefetch.py` lock from `/tmp/moq-bench.lock`**:
  - Replace `with exclusive():` in `runner/prefetch.py:main()` with a dedicated
    blocking `flock` on `args.cache / ".prefetch.lock"` (creating `args.cache`
    first), preserving safe concurrent prefetch calls without blocking or
    failing against `runner` / `runner.voice` captures.
  - Add a unit test in `runner/test_runner.py` verifying `prefetch` succeeds
    while `host.exclusive()` is held.
- **Validation**:
  - Verify `site/test/run` wall time drops materially, `site/node_modules` in a
    fresh worktree takes 0 MiB extra disk, `git status` stays clean, and
    `site/dist` contains zero symlinks.
  - Verify `just check` and `just ci` on Linux (including `cache-scopes` and
    `quest-check`).

## Hosts

- linux - shared worktree caches, adapter builds, `site/test/run`, and `prefetch` lock tests run on Linux

## Related

- [Fix local MoQ flake override, versioned CLI metrics, and cached JS builds](/quest/m3/moq-override-and-js-build.md) - adds content-hashed caching to `adapters/moq-js-build` (`moq-js-relay` / `voice-moq-js`)
- [Make quick a true ~5-minute diagnostic loop with cached inputs and multi-core grading](/quest/m3/fast-quick-inner-loop.md) - adds `$BENCH_CACHE_DIR/stamped/` shared fixture cache
- [Retire adapters/voice-moq-native into stock moq CLI and drop Cargo from flake.nix](/quest/m3/retire-voice-moq-native-crate.md) - removes `adapters/voice-moq-native/build` altogether once upstream lands
