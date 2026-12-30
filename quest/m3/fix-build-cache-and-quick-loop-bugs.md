# [S] Fix shared build cache, Astro test races, moq-js-build override, and quick/stamped cache bugs

## Goal

Fix concrete reliability, race, disk-waste, and thread-oversubscription bugs
introduced across the recent worktree-cache, MoQ-override, live-slot, and
`just quick` PRs
([#261](https://github.com/moq-dev/bench/pull/261),
[#264](https://github.com/moq-dev/bench/pull/264),
[#265](https://github.com/moq-dev/bench/pull/265),
[#266](https://github.com/moq-dev/bench/pull/266)), plus isolate
`runner/test_build.py` from the real host benchmark lock
([#303](https://github.com/moq-dev/bench/issues/303),
[#311](https://github.com/moq-dev/bench/issues/311)), without altering
published Epoch 1 schemas or profiles.

## Plan

Decided 2026-12-30 (maintainer, `/quest-plan` 24-hour PR audit):

- ✅ Fold duplicate host-lock test issues
  [#303](https://github.com/moq-dev/bench/issues/303) and
  [#311](https://github.com/moq-dev/bench/issues/311) (`runner/test_build.py`
  taking real `/tmp/moq-bench.lock`) into this quest since it already modifies
  `runner/test_build.py` (rejected: create a separate CI-flakiness quest).

Grounded in direct code inspection of `HEAD` during the 2026-12-29 24-hour PR
audit:

- **Fix `runner/build_cache.py` symlink & publish-order bugs (#266)**:
  - In `_permissions()` (`runner/build_cache.py:19-26`), skip symlinks
    (`if child.is_symlink(): continue`) as a guard so symlinked directories
    inside `site/node_modules` never have permissions mutated outside the cache
    entry.
  - Apply `_permissions()` to children inside `staged` **before** atomic
    `staged.rename(entry)` (`runner/build_cache.py:49-50`), tightening `entry`
    itself immediately after rename so an interruption never publishes a
    writable/half-chmodded entry.
  - Use `os.path.lexists(entry)` and handle broken symlinks or stray regular
    files cleanly at lines 37–39 (`shutil.rmtree` currently raises
    `NotADirectoryError` on files, and `entry.exists()` returns `False` on
    broken symlinks).
- **Isolate parallel `astro build` caches in `site/test/` (#266)**:
  - `site/astro.config.ts:9-10` pins `cacheDir: "./.astro/cache"` and
    `vite: { cacheDir: "./.astro/vite" }` while `site/test/data.test.ts:124-126,
    157-164` launches 4–6 concurrent `bun astro build` processes sharing
    `cwd: site` (isolating only `--outDir`).
  - Allow an env override (e.g., `BENCH_ASTRO_CACHE_DIR`) in
    `site/astro.config.ts` and give each parallel test build in
    `site/test/fixture.ts` its own temp cache dir so parallel builds cannot
    corrupt shared Astro/Vite cache files.
- **Fix `adapters/compile.py` & `site/scripts/install` cache keys (#266)**:
  - Use `or` fallbacks (`os.environ.get("CC") or "cc"`, `RUSTC`,
    `CARGO_TARGET_DIR`) at `adapters/compile.py:28,39,44` so empty-string env
    vars don't resolve to CWD (`IsADirectoryError`) or wrong target paths.
  - Drop `Path("flake.lock")` from `voice-moq-native`'s cache key
    (`adapters/compile.py:37`), since Cargo reads only `Cargo.toml`,
    `Cargo.lock`, and `src/**/*.rs`.
  - Include `site/scripts/install` and `runner/build_cache.py` in the
    `site-modules` cache key (`site/scripts/install:16`).
- **Fix `adapters/moq-js-build` `path:` override symlink collision (#261)**:
  - When `--override-input moq path:../moq` has a different `bun.lock`,
    `flake.nix:113-120` sets `BENCH_MOQ_SRC == BENCH_MOQ_MODULES`. Line 58
    copies `js` (including `js/*/node_modules` symlinks) and line 59 runs
    `cp -r` over those same symlinks without `--remove-destination`, failing
    with `File exists` on GNU `cp`.
  - Exclude `*/node_modules` when copying and hashing `${sources[@]}` (and
    clean stale `js/*/node_modules` before copying `modules`), eliminating both
    the `File exists` crash and double-hashing of workspace `node_modules`.
  - Add a `Cache` regression test in `adapters/test_build.py` exercising
    `BENCH_MOQ_SRC == BENCH_MOQ_MODULES` with workspace symlinks.
- **Fix `runner/quick.py`, `runner/stamped.py`, and diagnostic grading threads
  (#264)**:
  - Derive `runner/quick.py`'s Voice reply dropout scenario from the selected
    epoch's policy instead of branching on a hardcoded `registry.SELECTED.number >= 4`
    ternary (`runner/quick.py:26`, updated from the earlier `"tts-blackout-2000"`
    literal in PR `#309`), wire `registry.choose(parser)` (`--epoch`) and
    `--cache`, and call `check_support()`, `perceptual.prefetch()`, and
    `model_dir()` upfront before building adapters or stamping multi-GB inputs.
  - In `runner/stamped.py`, include `runner/stamped.py` and Voice policy
    stamping parameters in `_key()`, and store A/V stamped clips per duration
    (so `smoke` `[40]`, `quick` `[40, 60, 70]`, and `av` `[40, 60, 65, 70]`
    reuse shared duration directories instead of duplicating 20–30+ GB of Y4M;
    no extra `flock` is needed because both runners already hold `exclusive()`).
  - Split/cap `--threads` between concurrent `video.measure` (`libvmaf`) and
    `render` (`x264`) inside `grader/grade.py:106-114` / `runner/batch.py:97`
    so diagnostic runs do not oversubscribe cores >2× (e.g., passing
    `-threads 128` to both on 128-core `azure-arm`).
- **Fix `adapters/live_slots.py` CPU affinity & edge cases (#265)**:
  - Use `len(os.sched_getaffinity(0))` (matching `runner/batch.py:109`) rather
    than raw `os.cpu_count()`, enforce `value.isascii() and value.isdecimal()`,
    and use `os.fstat(directory)` with a numeric-UID fallback instead of
    `pwd.getpwuid(os.stat(root).st_uid)` (`adapters/live_slots.py:31,35,89`).
- **Isolate `runner/test_build.py:Build.test_av` from `/tmp/moq-bench.lock`
  (#303, #311)**:
  - `Build.test_av` (`runner/test_build.py:135`) calls `av.run()`, which takes
    the real host-wide `/tmp/moq-bench.lock` via `runner/host.py:exclusive()`,
    causing parallel worktrees running `just ci` on a shared host to fail
    immediately with `BlockingIOError`.
  - Patch `host.LOCK` to a private path under `self.root` inside `Build.test_av`
    (matching `runner/test_runner.py` and `runner/test_voice.py`) while keeping
    the shared nonblocking lock untouched for real measurements.
- **Validation**:
  - Add unit tests in `runner/test_build.py`, `adapters/test_build.py`,
    `adapters/test_live_slots.py`, `runner/test_runner.py`,
    `runner/test_batch.py`, and `site/test/` covering every fix above
    (including proving `Build.test_av` succeeds while another process holds
    `host.LOCK`).
  - Run `just check` and `just ci` on Linux.

## Hosts

- linux - build cache, `moq-js-build`, stamped cache, live slots, and site tests run on Linux

## Closes

- [moq-dev/bench#303](https://github.com/moq-dev/bench/issues/303)
- [moq-dev/bench#311](https://github.com/moq-dev/bench/issues/311)
