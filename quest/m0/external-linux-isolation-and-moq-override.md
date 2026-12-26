# [M] Fix external Linux host isolation, batch CPU detection, and local moq overrides

## Goal

Eliminate hidden host-environment failures that break external Linux
contributors running `moq-dev/bench` on their own machines: ambient proxy and
`MOQ_*` env vars breaking isolated loopback calls, `/run` tmpfs clobbering when
`/run/netns` does not yet exist, `psutil.cpu_count(logical=False)` returning
`None` in `runner/batch.py`, missing cache-dir passthrough in calibration
scripts, and the broken `nix develop --override-input moq path:../moq` workflow
documented in `README.md`.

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
- **`/run` tmpfs clobbering in `runner/netns.py:setup()`**: on fresh Linux
  installs where `/run/netns` does not exist yet, `setup()` runs
  `mount -t tmpfs tmpfs /run`, hiding `/run/user/$UID` (`$XDG_RUNTIME_DIR`),
  `/run/current-system`, `/run/dbus`, and `/run/systemd/resolve` inside the
  capture namespace.
- **`runner/batch.py:size()` crashes when `psutil.cpu_count(logical=False)` is
  `None`**: on containers, cloud VMs, and some ARM64 boards, `psutil` returns
  `None` for physical core count, raising `TypeError` in `min(...)`.
- **`README.md`'s `nix develop --override-input moq path:../moq` fails every
  MoQ run**: a local `path:` flake input has no `moq.rev`, so `flake.nix`
  writes `"unpinned"` to `$BENCH_MOQ_NATIVE/revision` and `BENCH_MOQ_REVISION`,
  which immediately fails `PIN.fullmatch` and `pin != MOQ_REV` (read statically
  from `flake.lock`) even during diagnostic runs.
- **Calibration scripts ignore `--cache` / `BENCH_CACHE_DIR`**:
  `runner/calibrate.py` invokes `grader/stamp` without `--cache`, and
  `grader/voice/calibrate.py` defaults to `Path.home() / ".cache/moq-bench"`
  without respecting `BENCH_CACHE_DIR` / `XDG_CACHE_HOME`.

Implementation steps:

1. **Sanitize the capture environment at the supervisor boundary (`runner/supervisor.py`, `adapters/chromium/driver.mjs`)**:
   - Strip proxy variables (`HTTP_PROXY`, `HTTPS_PROXY`, `ALL_PROXY`,
     `NO_PROXY`, both upper and lower case) and `MOQ_*` variables from the
     child environment passed to `subprocess.Popen` in `runner/supervisor.py:launch()`,
     and set a capture-local `XDG_RUNTIME_DIR` inside the capture scratch
     directory (unless overridden by `room.py`) so host desktop/session paths
     under `/run/user/$UID` never bleed into or vanish inside the netns.
   - Add `--no-proxy-server` to `FLAGS` in `adapters/chromium/driver.mjs`.

2. **Avoid wiping `/run` in `runner/netns.py:setup()` and guard `cpu_count` in `runner/batch.py`**:
   - In `runner/netns.py:setup()`, when `/run/netns` does not exist on the host,
     mount an unprivileged `overlay` on `/run` backed by a private `tmpfs`
     upper/work dir (supported on Linux >= 5.11, well below our 6.13 floor)
     so `mkdir -p /run/netns` succeeds while preserving all existing `/run/*`
     entries; fall back to `mount -t tmpfs tmpfs /run` only if unprivileged
     overlayfs is unavailable (with the isolated `XDG_RUNTIME_DIR` from step 1
     preventing broken runtime dirs).
   - In `runner/batch.py:size()`, fall back cleanly from
     `psutil.cpu_count(logical=False)` to `os.cpu_count() or 1` when `None`.

3. **Support local `--override-input moq path:../moq` in diagnostic mode without weakening published pinning (`flake.nix`, `runner/matrix.py`, `runner/transport.py`, `runner/voice/contract.py`)**:
   - In `flake.nix`, when `moq.rev` is absent (local `path:` override or dirty
     tree), stamp a deterministic local identifier
     `local-<12-hex-sha256-of-moq.outPath>` (or `moq.dirtyRev` normalized)
     instead of the invalid string `"unpinned"`.
   - Keep `MOQ_REV` from `flake.lock` strictly mandatory for every full run
     (`diagnostic is None`) and inside `publish/run.py` / `publish/voice.py`
     (`AGENTS.md` Rule 3 & Rule 5). In diagnostic-only runs (`runner/__main__.py`
     and `runner/voice/run.py` with `diagnostic is not None`), accept a
     `local-*` or `BENCH_MOQ_REVISION`-matching pin when `BENCH_MOQ_REVISION`
     differs from `flake.lock`, printing a clear notice that the run used an
     overridden local `moq` input and cannot be published.
   - Document in `README.md` that `--override-input moq path:../moq` works for
     diagnostic runs (and note how to update `adapters/voice-moq-js/package.nix`'s
     FOD hash if `../moq/bun.lock` changed).

4. **Wire shared cache resolution through calibration tools (`runner/calibrate.py`, `grader/voice/calibrate.py`)**:
   - Accept `--cache` in `runner/calibrate.py` and default both
     `runner/calibrate.py` and `grader/voice/calibrate.py` to the shared cache
     resolver (`BENCH_CACHE_DIR` -> `XDG_CACHE_HOME/moq-bench` ->
     `~/.cache/moq-bench`), passing `--cache` to `grader/stamp`.

5. **Verify**:
   - Add unit tests in `runner/test_runner.py`, `runner/test_batch.py`, and
     `runner/test_voice.py` covering:
     - proxy env vars (`HTTP_PROXY=http://127.0.0.1:1`) and ambient `MOQ_*`
       vars stripped before capture launch,
     - `netns.setup()` preserving `/run` entries when `/run/netns` is absent
       (or falling back cleanly with isolated `XDG_RUNTIME_DIR`),
     - `runner/batch.py:size()` succeeding when `psutil.cpu_count(logical=False)`
       returns `None`,
     - diagnostic verification accepting an overridden `local-*` `moq` revision
       while full/published verification (`verify()` default and `publish/`)
       strictly rejects anything other than `flake.lock`'s `MOQ_REV`.
   - Run `just check` and `just ci`.

## Waiting

- Maintainer: confirm how diagnostic runs should treat `--override-input moq path:../moq` pins.
  - Allow `BENCH_MOQ_REVISION` (including deterministic `local-<hash>` when `moq.rev` is absent) in diagnostic-only runs while keeping full and published runs strictly locked to `flake.lock` `MOQ_REV` (Recommended) - makes the `README.md` local-override workflow actually work for MoQ developers without weakening published run anti-tamper guarantees.
  - Require `--allow-local-moq` explicitly even in diagnostic runs - adds a second flag for developers to remember, though makes mismatched pins impossible to miss accidentally.
  - Reject local `path:` overrides and update `README.md` to require `git+file:` with a bumped `flake.lock` - forces committing and relocking on every local MoQ edit.

## Hosts

- linux - unprivileged netns, overlayfs, and batch runner tests run on Linux

## Related

- [Add one-command repro CLI, preflight doctor, and quest-free just recipes](/quest/m1/one-command-repro-and-doctor.md) - introduces `default_cache()` / `BENCH_CACHE_DIR` shared by calibration scripts
- [Enforce complete component version pins across all A/V and Voice adapters](/quest/m0/complete-adapter-version-pinning.md) - shares `MOQ_REV` verification in `runner/voice/contract.py`
