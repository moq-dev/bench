# [M] Accelerate publish bundle, synthetic fixtures, publisher I/O, and site PR tests toward hardware limits

## Goal

Eliminate the root-cause serialization, redundant FFmpeg encoding, and 16 cold
300-page Astro builds across `publish/` and `site/` — driving
`publish/bundle.py` down to its ~2.5 s single-WASM `brotli-11` physics floor,
`publish synthetic` from 5.32 s down to `< 0.5 s` (and removing
`ffmpeg-headless` from `devShells.publish`), `site/test/run` into a fast
in-process + micro-fixture PR suite with zero lost assertions, and `publish`
verification/pull/upload into parallel single-pass I/O — without imperative
disk-cache crutches or kicking compatibility tests out of PR tier.

## Plan

Decided 2027-01-02 (maintainer & orchestrator, `/quest-plan` grounded in host
profiling on 24-core Intel Core Ultra 7 270K Plus):

- ✅ Make `publish/bundle.py`, `publish synthetic`, and `site/test/run`
  intrinsically fast first instead of wrapping slow code in `$BENCH_CACHE_DIR`
  caches (`bundle-sizes`, `synthetic-clips`) or moving 14 cold 300-page Astro
  builds into a `gate` `site-compat` suite (rejected: caching 12 redundant
  FFmpeg encodes and deferring 14 cold builds to `gate`).
- ✅ Replace `publish/synthetic.py`'s FFmpeg `libx264` + `drawtext` renders
  with a tiny browser-playable static MP4 placeholder (~1–3 KiB valid H.264/MP4
  bytes) and drop `ffmpeg-headless` from `devShells.publish` (`flake.nix:165`):
  verified that zero `publish/` or `site/` tests probe or decode synthetic
  MP4 frames (they check `st_nlink == 1`, `st_size > 0`, SHA-256, `existsSync`,
  and `Content-Type: video/mp4`), while a valid tiny MP4 keeps `just site`
  human `<video>` previews working cleanly.
- ✅ Keep `site/src/components/BundleSizes.astro` tested in `site/test/run` by
  emitting a deterministic synthetic `bundle-sizes.json` fixture during
  `site/test/run` instead of re-running `site/scripts/bundle` (leaving real
  `esbuild` + `brotli-11` verification to `[tests.bundle]`, `just site`, and
  `.github/workflows/bench.yml`).

Measured baselines on 24-core host:
- `publish/bundle.py:measure()` takes **9.365 s** (and `publish/test_bundle.py`
  runs it twice serially = ~19 s) vs **2.494 s** for the single slowest
  `brotli --quality=11` input (`libav-6.10.9.0-opus-aac-af.wasm.wasm`,
  `1,769,215 B`).
- `python3 -m publish synthetic` takes **5.323 s** (`ProcessPoolExecutor(5)`
  defeats `@cache` on `synthetic.py:250` `clip()`, causing 12 FFmpeg encodes,
  pure-Python `math.sin` WAV loops in `synthetic_voice.py:276-282`, 22,000
  files including unused `RUNS[:-1]` evidence, and double SHA-256 hashing).
- `site/test/run` runs `publish synthetic` **twice** (`site/test/run:9` +
  `pages.test.ts:185`), runs `publish/bundle.py` redundantly, and spawns **16
  cold full-site ~300-page Astro builds** with wiped `.astro/{cache,vite}-*`
  and `RAYON/ROLLDOWN/TOKIO=1` throttling (`site/test/fixture.ts:150-182`).

Implementation steps:

- **Parallelize `publish/bundle.py` to the ~2.5 s `brotli-11` floor (`publish/bundle.py`, `publish/test_bundle.py`)**:
  - Replace `shutil.copytree` + recursive `chmod` (`bundle.py:187-196`) with
    symlinks to `BENCH_MOQ_SRC/js/*` and a writable `@moq/libav` directory
    holding symlinked package files + `dist -> libav`. Update `_input_path()`
    (`:30-37`), `discover_worklets()` (`:56-60`), and `assert_workers_captured()`
    (`:135`) to allow resolved targets strictly inside `(root.resolve(),
    source.resolve(), libav.resolve())` while preserving all path-escape
    rejection tests in `publish/test_bundle.py`.
  - Run all `esbuild` package/worklet builds and all `compressed()` calls
    concurrently via `ThreadPoolExecutor`, piping bytes to `brotli --quality=11
    --no-copy-stat` via `stdin` instead of creating a `TemporaryDirectory` +
    temp file per asset (`bundle.py:160-169`).
  - Run `publish/test_bundle.py:66-67`'s two `measure()` calls concurrently so
    PR `[tests.bundle]` completes in ~3 s instead of ~19 s.
- **Make `publish synthetic` `< 0.5 s` and drop `ffmpeg-headless` from
  `devShells.publish` (`publish/synthetic.py`, `publish/synthetic_voice.py`,
  `publish/__main__.py`, `flake.nix`)**:
  - Replace `synthetic.py:250` `clip()` FFmpeg `libx264` encoding with a tiny
    valid browser-playable MP4 placeholder (zero FFmpeg subprocesses) and
    remove `ffmpeg-headless` from `devShells.publish` (`flake.nix:165`).
  - Vectorize `synthetic_voice.py:276-282` (`conversation()` WAV synthesis) in
    NumPy instead of a 480k-iteration Python `math.sin` loop.
  - Skip writing unused per-seed evidence files for historical synthetic runs
    (`RUNS[:-1]`, which only contribute `run.json` to trends) and avoid
    re-hashing every freshly written file a second time in `made()`.
- **Eliminate 16 cold 300-page Astro builds in `site/test/` (`site/src/lib/data.ts`,
  `site/test/{run,fixture.ts,data.test.ts,pages.test.ts}`)**:
  - Refactor `site/src/lib/data.ts:304` so `BENCH_DATA` loading is
    injectable/resettable instead of a non-resettable module singleton
    (`const cached = {}`).
  - Test `runs()` refusals (`unknown`, `synthetic` under `BENCH_PUBLIC=1`),
    `empty`, `parse()`, `llms.ts`, and data projections directly in-process in
    `bun test`, keeping 1 real `BENCH_PUBLIC=1` Astro build rejection smoke.
  - Shrink multi-epoch / single-suite / dropped-ending Astro build fixtures
    (`data.test.ts:177,203,249-250,303-308`, `pages.test.ts:190,457`) from
    ~300-page full matrices down to minimal 1–2 cell fixtures that still
    exercise every canonical-link, `noindex`, single-suite, and retained-epoch
    HTML assertion; delete the duplicate `retained(3)` build (`data.test.ts:177`
    vs `:250`) and the redundant second full `publish synthetic` spawn
    (`pages.test.ts:185`, building a tiny Epoch-2 A/V-only fixture directly).
  - Reuse a warmed Vite/Astro cache cleanly across sequential fixture builds
    (or render via Astro's Container API where applicable) instead of wiping
    `.astro/vite-*` 15 times with 1-thread throttling.
  - In `site/test/run`, emit a deterministic synthetic `bundle-sizes.json`
    fixture (so `BundleSizes.astro` stays fully rendered and tested) instead of
    re-running `site/scripts/bundle`.
- **Parallelize `publish` verification/pull/upload & make `publish/ci/upload`
  single-pass (`publish/run.py`, `publish/__main__.py`, `publish/ci/upload`)**:
  - Parallelize `publish/run.py:163-179` (`complete()`) seed verification and
    SHA-256 hashing across worker threads/processes and stop parsing
    `index.json` and `report.json` twice.
  - Parallelize `publish/__main__.py:92-102` (`pull()`) R2 `run.json` downloads
    (matching `site/scripts/evidence.ts`'s 16-worker pool) and upload generated
    report assets (`charts/*.svg`, `summary.json`, `results.md`, `files.json`,
    `index.json`) concurrently via `create_all()` before the final `run.json`
    barrier write (`publish/__main__.py:80-86`).
  - Eliminate double decryption/unpacking in `publish/ci/upload:19-26`: stream
    `age --decrypt | python3 -I publish/unpack.py --extract` **once** into a
    private staging temp dir, running all `unpack.py` validations inline,
    deleting the temp dir on any error, and atomically renaming to
    `$RUNNER_TEMP/run` only on clean EOF. (Note: `publish/ci/upload` is a
    release cutover per `publish/README.md`.)
- **Verification**:
  - Record `>= 5` alternating A/B `quest gate` trials (median + range) for
    `publish/bundle.py`, `publish synthetic`, `publish/test_bundle.py`, and
    `site/test/run`.
  - Run `just check` and `just ci` (and verify `just site` renders playable
    `<video>` previews locally).

## Hosts

- linux - runs `site`, `bundle`, `publish`, and `quest gate` A/B trials on Linux

## Required

- [Verify and cut over to Voice Epoch 4](/quest/m3/verify-voice-epoch-4.md) - freezes `publish/` and `site/` release inputs until the rehearsed Voice Epoch 4 cutover completes

## Related

- [Eliminate redundant Astro builds, FFmpeg renders, and brotli-11 re-bundling in site PR tests](/quest/m3/speed-up-site-pr-tests-and-cache-bundles.md) - evaluates whether any disk cache or `site-compat` split is still needed after these root-cause speedups land
- [Simplify @moq worklet discovery in publish/bundle.py](/quest/m3/simplify-bundle-worklet-discovery.md) - sibling `publish/bundle.py` worklet-discovery cleanup
- [Fix macOS publish support, flake publish guard, Worker range/HEAD, and cache scopes](/quest/m3/fix-publish-macos-worker-and-cache-scopes.md) - sibling `publish/` and `site/worker` fixes
- [Eliminate runner batch starvation, per-capture sync/proc overhead, and bloated Nix publish shells](/quest/m3/eliminate-runner-batch-host-and-flake-overhead.md) - companion `flake.nix` `devShells.upload` split
