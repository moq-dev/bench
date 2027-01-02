# [M] Fix macOS publish support, flake publish guard, Worker range/HEAD, and cache scopes

## Goal

Fix verified infrastructure, publisher, Cloudflare Worker, and test-cache bugs:
restore advertised `aarch64-darwin` local `publish`/`site` execution, enforce
the `moq-modules.lockMatches` guard in `devShells.publish`, fix
`publish/report.py` / `publish/__main__.py` / `runner/quick.py` edge-case
crashes, harden R2 upload ordering and `site/worker/index.ts` `Range`/`HEAD`
handling, and close `test_cache.py` / `quest.toml` blind spots that currently
drop `grader/` wrapper scripts from 11 task cache keys.

## Plan

Decided 2026-12-31 (orchestrator, `/quest-plan` from repo-wide read-only bug
hunt):

- ✅ Group these small, surgical publish/infra/cache fixes into one `[M]` quest
  rather than creating 6 separate `[XS]` quests, keeping each subsystem cleanly
  covered with unit tests (`publish/test_publish.py`,
  `site/test/worker.test.ts`, `test_cache.py`).
- ✅ Keep `test_cache.py` blind-spot fixes surgical here (dotted `-m` package
  detection and tracing extensionless `grader/` CLI wrappers + bash helper
  scripts) and add only the missing CLI wrapper paths to affected `quest.toml`
  entries without widening globs to `grader/**`; full cross-suite cache scope
  decoupling and explicit non-test narrowing live in
  [Decouple A/V and Voice cache scopes and eliminate redundant pre-push runs](/quest/m9/decouple-suite-cache-scopes-and-drop-all-from-ci.md)
  (decided 2027-01-02 audit reconciliation — rejected: widening `quest.toml` to
  `grader/**` here and undoing `m9` suite decoupling).

Implementation steps:

- **macOS (`aarch64-darwin`) `publish` / `site` support**:
  - In `publish/run.py:217-220`, guard `/proc/cpuinfo` reading in `machine()`
    with a Darwin/non-Linux fallback (e.g., `sysctl -n machdep.cpu.brand_string`
    falling back to `platform.processor() or platform.machine()`) so
    `publish synthetic`, `publish preview`, `publish.test_publish`,
    `site/test/run`, and `just site` work locally on `aarch64-darwin` as
    documented in `flake.nix:113-116`.
- **`flake.nix` `devShells.publish` `moq-modules` guard**:
  - Factor out one shared `bench-moq-modules` binding in `flake.nix` using the
    `if moq-modules.lockMatches then moq-modules else if moq-pinned then throw
    ... else moq.outPath` check and use it in both `devShells.default` and
    `devShells.publish` (`flake.nix:155`), preventing stale FOD `node_modules`
    from silently feeding `publish/bundle.py` on local `--override-input moq`
    or stale pins.
- **`publish/report.py`, `publish/__main__.py`, and `runner/quick.py` bugs**:
  - In `publish/report.py:303`, replace eager
    `data["groups"].get("budget", data["groups"]["dropout"])` with lazy lookup
    so runs without a `"dropout"` group do not raise `KeyError`.
  - In `publish/__main__.py:20-32`, replace `selected_registry()`'s fragile
    epoch-disjointness heuristic with explicit suite-scoped selection so
    overlapping A/V and Voice epoch numbers never collide. Preserve the
    existing suite-less `report`, `pull`, `diff`, and `synthetic` commands,
    which do not accept `--suite`, by selecting their registry from the input
    path or command context rather than requiring a new flag.
  - In `runner/quick.py:139-158`, validate A/V `report["epoch"]` against
    `av_registry.SELECTED.number` (matching Voice at line `156`), fix the
    off-by-one path depth check in BOTH branches (A/V `len(relative) < 7` and
    Voice `len(relative) < 6`), and test both branches.
- **Worker `run.json` gating, `Range`/`HEAD` fixes, and `publish/unpack.py`
  tests**:
  - Keep `publish/__main__.py`'s existing upload order (`run.json` uploaded
    last so an interrupted upload never looks finished), and update
    `site/worker/index.ts:39-44` to gate report files (`summary.json`,
    `results.md`, `charts/*.svg`) on `run.json` existing (in addition to
    `files.json`) so an interrupted upload between `files.json` and `run.json`
    cannot expose partial report files pointing to a missing `run.json`.
  - In `site/worker/index.ts:47-51,81-84`, guard `length === 0` on `Range`
    responses (returning `416` with `bytes */0` instead of invalid `206` with
    `Content-Range: bytes 0--1/0` on 0-byte `timeline.jsonl`) and evaluate
    conditional request headers (`If-None-Match`, `If-Modified-Since`,
    `If-Match`, `If-Unmodified-Since`) on `HEAD`.
  - Add tests in `site/test/worker.test.ts` for 0-byte `Range`, conditional
    `HEAD`, empty `latest.json` (`runs: []`), and direct `runs/.../summary.json`
    without `files.json`.
  - Add a direct unit test suite for `publish/unpack.py` covering trailing
    non-zero tar bytes, multiple top-level directories, missing/extra top-level
    files, sparse members, non-zero-size directory entries, and out-of-order
    parent directories.
- **Close `test_cache.py` & `quest.toml` blind spots**:
  - Fix `test_cache.py:100`: check `(ROOT / name.replace(".", "/")).is_dir()`
    instead of `(ROOT / name).is_dir()` for dotted `-m` package invocations.
  - Extend `test_cache.py` to trace extensionless `grader/` CLI wrappers
    (`grader/grade`, `grader/stamp`, `grader/voice/grade`) launched by runner
    modules and direct script invocations inside bash test entrypoints (such as
    `site/test/run` calling `site/scripts/install` and `site/scripts/bundle`).
  - Add the missing `grader/voice/grade`, `grader/grade`, and `grader/stamp`
    wrapper entries to the affected `quest.toml` tasks without widening globs
    to `grader/**` or `grader/voice/**` (leaving cross-suite scope decoupling
    to `/quest/m9/decouple-suite-cache-scopes-and-drop-all-from-ci.md`).
- Run `just check` and `just ci`.

## Related

- [Simplify @moq worklet discovery in publish/bundle.py](/quest/m3/simplify-bundle-worklet-discovery.md) - owns `@moq/net` worklet collection and regex worker-scanner removal in `publish/bundle.py`
- [Harden capture, resume, and publish verification parity and anti-tamper evidence binding](/quest/m3/harden-runner-publish-verification-parity.md) - sibling publish/runner verification parity work
- [Decouple A/V and Voice cache scopes and eliminate redundant pre-push runs](/quest/m9/decouple-suite-cache-scopes-and-drop-all-from-ci.md) - owns cross-suite `quest.toml` scope decoupling and explicit non-test narrowing

## Required

- [Verify and cut over to Voice Epoch 4](/quest/m3/verify-voice-epoch-4.md) - freezes publisher and cache inputs until the rehearsed Epoch 4 cutover completes
