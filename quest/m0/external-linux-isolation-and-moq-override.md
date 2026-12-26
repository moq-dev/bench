# [M] Fix external Linux host isolation, batch CPU detection, and local moq overrides

## Goal

Eliminate hidden host-environment failures that break external Linux
contributors running `moq-dev/bench` on their own machines: ambient proxy and
`MOQ_*` env vars breaking isolated loopback calls, vanished `$XDG_RUNTIME_DIR`
paths when `netns.setup()` mounts a private `/run` tmpfs,
`psutil.cpu_count(logical=False)` returning `None` in `runner/batch.py`,
missing cache-dir passthrough in calibration scripts, and the broken
`nix develop --override-input moq path:../moq` workflow documented in
`README.md`.

## Plan

Verified external-contributor failures on `main`:

- **Proxy and `MOQ_*` env leakage into isolated netns**: on corporate or
  university Linux hosts with `HTTP_PROXY`/`HTTPS_PROXY`/`ALL_PROXY` set,
  Python `urllib.request.urlopen("http://127.0.0.1:...")` in
  `adapters/moq-native/adapter.py`, `adapters/moq-js-direct/run`,
  `adapters/moq-js-relay/run`, and `adapters/voice-moq-js/run`, plus Chromium
  (`adapters/chromium/driver.mjs` lacks `--no-proxy-server`), attempt to reach
  the external proxy from inside the route-less netns and fail. Likewise,
  ambient `MOQ_*` env vars are stripped only in `adapters/moq-native/adapter.py`,
  not in `voice-moq-native`, `voice-moq-js`, or `moq-js-relay`.
- **Vanished `$XDG_RUNTIME_DIR` when `/run/netns` is absent**: on fresh Linux
  installs where `/run/netns` does not exist yet, `runner/netns.py:setup()`
  mounts a private `tmpfs` over `/run` (preserving existing locked submounts
  like `/run/user/$UID` via overlayfs is rejected by Linux `>= 5.14` in
  unprivileged user namespaces), so an inherited `XDG_RUNTIME_DIR=/run/user/$UID`
  points to a missing directory inside the capture namespace.
- **`runner/batch.py:size()` crashes when `psutil.cpu_count(logical=False)` is
  `None`**: on containers, cloud VMs, and some ARM64 boards, `psutil` returns
  `None` for physical core count, raising `TypeError` in `min(...)`.
- **`README.md`'s `nix develop --override-input moq path:../moq` fails every
  MoQ A/V and JS Voice run, and silently measures old crates on Voice Native**:
  a local `path:` flake input has no `moq.rev`, so `flake.nix` writes
  `"unpinned"` to `$BENCH_MOQ_NATIVE/revision` and `BENCH_MOQ_REVISION`, which
  immediately fails `PIN.fullmatch` and `pin != MOQ_REV` (read statically from
  `flake.lock`) even during diagnostic runs and `publish preview`. Meanwhile,
  `adapters/voice-moq-native/Cargo.toml` pins the `moq` crates by git rev in
  `Cargo.lock`, so an overridden flake input does not reach `voice-moq-native`
  and would silently measure the old Cargo-locked crates.
- **Calibration scripts ignore `--cache` / `BENCH_CACHE_DIR`**:
  `runner/calibrate.py` invokes `grader/stamp` without `--cache`, and
  `grader/voice/calibrate.py` defaults to `Path.home() / ".cache/moq-bench"`
  without respecting `BENCH_CACHE_DIR` / `XDG_CACHE_HOME`.

Implementation steps:

1. **Sanitize the capture environment at the supervisor boundary (`runner/supervisor.py`, `adapters/chromium/driver.mjs`)**:
   - Strip proxy variables (`HTTP_PROXY`, `HTTPS_PROXY`, `ALL_PROXY`,
     `NO_PROXY`, both upper and lower case) and `MOQ_*` variables from the
     child environment passed to `subprocess.Popen` in `runner/supervisor.py:launch()`.
   - Create and export an isolated capture-local `XDG_RUNTIME_DIR` inside the
     capture scratch directory (with `0700` permissions, keeping
     `runner/netns.py:setup()`'s existing `tmpfs` `/run` mount unchanged and
     letting `room.py` keep overriding `XDG_RUNTIME_DIR` for PulseAudio) so
     host paths under `/run/user/$UID` never bleed into or vanish inside the
     netns.
   - Add `--no-proxy-server` to `FLAGS` in `adapters/chromium/driver.mjs`.

2. **Guard physical core count in `runner/batch.py`**:
   - In `runner/batch.py:size()`, fall back cleanly from
     `psutil.cpu_count(logical=False)` to `os.cpu_count() or 1` when `None`.

3. **Support local `--override-input moq path:../moq` safely in diagnostic runs and local previews (`flake.nix`, `runner/matrix.py`, `runner/transport.py`, `runner/voice/run.py`, `runner/voice/contract.py`, `publish/run.py`, `publish/voice.py`)**:
   - In `flake.nix`, when `moq.rev` is absent (local `path:` override or dirty
     tree), stamp a deterministic local identifier
     `local-<12-hex-sha256-of-moq.outPath>` (or normalized `moq.dirtyRev`)
     instead of the invalid string `"unpinned"`.
   - Keep `MOQ_REV` from `flake.lock` strictly mandatory for every full run
     (`diagnostic is None`) and for `publish check` / `publish upload`
     (`AGENTS.md` Rule 3 & Rule 5).
   - In diagnostic-only runs (`runner/__main__.py` and `runner/voice/run.py`
     with `diagnostic is not None`) and in `python3 -m publish preview`
     (`preview=True` in `publish/run.py:capture()` and
     `publish/voice.py:capture()`, whose output can never be published), accept
     a `local-*` or `BENCH_MOQ_REVISION`-matching pin when `BENCH_MOQ_REVISION`
     differs from `flake.lock`, printing a clear notice that the run used an
     overridden local `moq` input and cannot be published.
   - Because `adapters/voice-moq-native/Cargo.toml` pins the `moq` crates by
     `Cargo.lock` git rev rather than the Nix flake input (until
     `/quest/m3/retire-voice-moq-native-crate.md` retires that crate onto
     `$BENCH_MOQ_NATIVE`), fail loud in `runner/voice/run.py` if a user runs
     `moq-native-direct` or `moq-native-relay` while `BENCH_MOQ_REVISION`
     differs from `flake.lock`'s `MOQ_REV`, pointing them to test via
     `moq-js-*` / A/V rows or bump `adapters/voice-moq-native/Cargo.toml`
     (`Cargo.lock`) and `flake.lock` together to a pushed commit so they never
     silently measure stale crates.
   - Document in `README.md` that `--override-input moq path:../moq` works for
     diagnostic A/V and `voice-moq-js` runs (plus `publish preview`), note the
     `voice-moq-native` Cargo pin caveat, and explain how to update
     `adapters/voice-moq-js/package.nix`'s FOD hash if `../moq/bun.lock`
     changed.

4. **Wire shared cache resolution through calibration tools (`runner/calibrate.py`, `grader/voice/calibrate.py`)**:
   - Accept `--cache` in `runner/calibrate.py` and default both
     `runner/calibrate.py` and `grader/voice/calibrate.py` to the shared cache
     resolver (`BENCH_CACHE_DIR` -> `XDG_CACHE_HOME/moq-bench` ->
     `~/.cache/moq-bench`), passing `--cache` to `grader/stamp`.

5. **Verify**:
   - Add unit tests in `runner/test_runner.py`, `runner/test_batch.py`,
     `runner/test_voice.py`, and `publish/test_publish.py` covering:
     - proxy env vars (`HTTP_PROXY=http://127.0.0.1:1`), ambient `MOQ_*` vars,
       and `XDG_RUNTIME_DIR` sanitized/isolated before capture launch,
     - `runner/batch.py:size()` succeeding when `psutil.cpu_count(logical=False)`
       returns `None`,
     - diagnostic verification and `publish preview` accepting an overridden
       `local-*` `moq` revision while full runs and `publish check`/`upload`
       strictly reject anything other than `flake.lock`'s `MOQ_REV`,
     - `runner/voice/run.py` refusing `moq-native-direct` / `moq-native-relay`
       when `BENCH_MOQ_REVISION != MOQ_REV` instead of silently measuring old
       Cargo-locked crates.
   - Run `just check` and `just ci`.

## Waiting

- Maintainer: confirm how diagnostic runs and `publish preview` should treat `--override-input moq path:../moq` pins.
  - Allow `BENCH_MOQ_REVISION` (including deterministic `local-<hash>` when `moq.rev` is absent) in diagnostic-only runs and `publish preview` while rejecting Voice `moq-native-*` and keeping full/published runs strictly locked to `flake.lock` `MOQ_REV` (Recommended) - makes the `README.md` local-override workflow actually work for MoQ developers without weakening published anti-tamper guarantees or silently measuring stale `voice-moq-native` crates.
  - Require `--allow-local-moq` explicitly even in diagnostic runs - adds a second flag for developers to remember, though makes mismatched pins impossible to miss accidentally.
  - Reject local `path:` overrides and update `README.md` to require `git+file:` with a bumped `flake.lock` - forces committing and relocking on every local MoQ edit.

## Hosts

- linux - unprivileged netns and batch runner tests run on Linux

## Related

- [Add one-command repro CLI, preflight doctor, and quest-free just recipes](/quest/m1/one-command-repro-and-doctor.md) - introduces `default_cache()` / `BENCH_CACHE_DIR` shared by calibration scripts
- [Enforce complete component version pins across all A/V and Voice adapters](/quest/m0/complete-adapter-version-pinning.md) - shares `MOQ_REV` verification in `runner/voice/contract.py`
- [Retire adapters/voice-moq-native into stock moq CLI and drop Cargo from flake.nix](/quest/m3/retire-voice-moq-native-crate.md) - eventually moves Voice native rows onto `BENCH_MOQ_NATIVE` so flake overrides reach them too
