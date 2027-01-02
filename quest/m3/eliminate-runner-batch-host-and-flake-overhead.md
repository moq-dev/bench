# [M] Eliminate runner batch starvation, per-capture sync/proc overhead, and bloated Nix publish shells

## Goal

Eliminate the ~1h47m of avoidable non-capture overhead on full single-host A/V
and Voice sweeps (closing in on the ~4.11 h A/V and ~2.5 h Voice real-time
media capture floors) and remove the single-worker Parakeet reload cliff on
`just quick` — fixing `runner/batch.py` tail-batch core starvation and
diagnostic batching, replacing 276–561× filesystem-wide `sync -f stage` calls,
parallelizing in-lock prep and `index()` tamper-check hashing, cutting per-scan
100 Hz `/proc` overhead and per-capture subprocess churn, and splitting minimal
`devShells.upload` in `flake.nix` — while strictly preserving `AGENTS.md`
Rules 2 and 5 (uncontended live capture, kernel netem, fail-closed receipts).

## Plan

Decided 2027-01-02 (maintainer & orchestrator, `/quest-plan` codebase audit):

- ✅ Keep full-matrix orchestration single-host and push single-host overhead
  near zero rather than adding a speculative cross-host capture/grading network
  pipeline (800 GB raw A/V wire transfer + new cross-host receipt trust
  boundary; `VISION.md` scales beyond one host by sharding suites across
  identical dedicated hosts).
- ✅ Keep `exclusive()` held from the start of all CPU-heavy preparation
  (`build()`, stamping, `--resume` verification) through every live capture and
  grading batch (`AGENTS.md` Rule 5) — leaving only lightweight network
  `prefetch()` and read-only cache-hit existence checks outside the lock — so a
  second concurrent `runner` or `just quick` fails fast on the nonblocking lock
  instead of saturating host CPUs or deleting/hard-linking `.assembled-*` files
  under a live capture (`stamped.py:96-100`). Accelerate prep *inside* the lock
  via parallelism instead.
- ✅ Keep `runner/cross_traffic.py` and `runner/flows.py` cleanly owned by
  [Fix cross-traffic accounting, sink lifecycle, and FlowObserver TCP scaling](/quest/m4/fix-cross-traffic-accounting-and-flow-observer.md)
  to avoid file-level conflicts across quests.

Implementation steps:

- **Fix batch core utilization, `just quick` Parakeet cliff, and `VOICE_BATCH`
  (`runner/batch.py`, `runner/__main__.py`, `runner/voice/run.py`,
  `runner/quick.py`)**:
  - Fix `runner/batch.py:93`: compute `threads = max(1, physical_cores //
    min(workers, len(captures)))` instead of `physical_cores // workers`,
    eliminating up to 87.5% idle cores on partial/tail batches.
  - Fix the `diagnostic` batch-1 cliff (`runner/batch.py:61-62`): allow
    diagnostic runs (`just quick`, `--adapter`, `--profile`) to batch-grade a
    phase's captures (amortizing the ~1.6 GB Parakeet TDT load across all 4–8
    Voice quick calls and utilizing multiple cores) while preserving
    incremental per-seed `.verified.json` persistence and `--keep-failed`
    semantics (`runner/test_voice_netem.py:55-79`, `runner/test_batch.py`).
  - Decouple A/V worker `MEMORY_BYTES` from Voice's 1.6 GB Parakeet footprint
    (`batch.py:20`) and raise `VOICE_BATCH` from `64` (`batch.py:22`) to
    `256+` (bounded by available disk/tmpfs) so a 561-call Voice sweep loads
    Parakeet twice (Clean + Impaired) instead of 10 times.
  - Parallelize `accept()` (`verify_seed` + hashing) across worker cores,
    eliminate duplicate `transport.verify()`/`verify_call()` runs between
    `capture()` and `accept()`, and **keep** the `fingerprint()` tamper-check
    comparison in `common.reports()` / `index()` (`runner/common.py:211-221`,
    which guards earlier accepted seeds against tampering by later same-user
    adapter processes and is relied on by `synthetic_voice.py:298`),
    parallelizing it across worker cores instead of removing it.
- **Eliminate per-capture `sync -f stage` and speed up in-lock prep
  (`runner/batch.py`, `runner/stamped.py`, `runner/__main__.py`,
  `runner/voice/run.py`, `runner/quick.py`)**:
  - Remove the redundant double `exclusive()` acquire/release cycles in
    `runner/voice/run.py:231-234` and `runner/quick.py:259-262`, acquire the
    nonblocking `exclusive()` lock before any CPU-heavy work (leaving only
    network `prefetch()` outside the lock), and run `build()`, `stamped.py`
    duration hashing/stamping, and `--resume` `verify_seed()` verification in
    parallel across worker cores inside the lock. Also drop the redundant
    `identify()` double-hash inside `runner/build_cache.py:35,64,69` where
    inputs are immutable `/nix/store` paths, and delete the dead
    `inspect.signature(measure)` shim at `runner/__main__.py:173`.
  - Replace `runner/batch.py:72`'s 276–561× filesystem-wide `sync -f stage`:
    stage Voice capture batches in memory (`tmpfs`/RAM scratch when available,
    ~2.5 GB for 256 calls, zero disk writeback), and for disk-backed 2.9 GB
    A/V captures flush only newly written grading/stamper files once per
    grading batch via targeted `os.fsync` / post-grade sync rather than
    flushing the entire mount before every single capture (verifying zero
    increase in `ContendedHost` writeback voids).
- **Cut per-capture subprocess & 100 Hz `/proc` monitor overhead
  (`runner/host.py`, `runner/wire.py`, `runner/netns.py`, `runner/supervisor.py`,
  `runner/voice/inputs.py`)**:
  - In `runner/host.py:345-346`, **preserve** the 10 ms (`SCAN_S`) thread
    discovery and `Outside.read()` cadence (required to keep Linux 6.12+
    sleep-booked waits below the 20 ms `ContendedHost` void threshold and to
    detect short-lived threads per `AGENTS.md` Rule 5; note the 400 Hz close
    path already reads only watched threads), and reduce CPU cost *per scan*
    instead (e.g., avoid redundant string parsing, `stat` calls, and
    allocations across unchanged `/proc/<pid>/stat` entries, verified with a
    `host.py` monitor CPU microbenchmark and all existing `host.py` contention
    tests). Also bound `wait_for_quiet()` (`host.py:38-43`) with a fail-fast
    ceiling instead of an infinite loop.
  - Remove redundant `check_support()` from `PhaseSupervisor.__init__()`
    (`runner/wire.py:265`), fix `Link.batch()` (`runner/netns.py:78`) not to
    append a duplicate `qdisc show` when the command already ends in `show`,
    consolidate `netns.setup()` (`runner/netns.py:217-255`) from ~17 shell
    subprocesses into `ip -batch` + minimal mounts, and pre-create static
    `compiler_trap` bin directories once per run (passing the per-capture log
    path via env var instead of writing 16 shell scripts per capture in
    `runner/supervisor.py:26-48`).
  - Replace `runner/wire.py:251-256`'s 10 ms `time.sleep(0.01)` loop with
    `pidfd_open` + `select`/`epoll` timed to the next step/sample deadline,
    and cache `echo_gain` + decoded reference WAVs once per run in
    `runner/voice/inputs.py:27-49` instead of re-reading and convolving RIRs
    561 times per Voice sweep.
- **Slim Nix shells for `upload` and pure-Python tasks (`flake.nix`,
  `.github/workflows/bench.yml`, `quest.toml`, `site/test/workflow.test.ts`)**:
  - Split a minimal `devShells.upload` (`python3` + `boto3`/`numpy`/`psutil`/`tomli-w`,
    `age`, `git`, `jq` — zero `BENCH_MOQ_MODULES`, `BENCH_MOQ_LIBAV`,
    `BENCH_LIVEKIT_CLIENT`, `BENCH_HLS_JS`, `esbuild`, `brotli`, or `bun`) for
    `publish/ci/upload` and pure-Python PR tasks (`cache-scopes`,
    `quest-check`, `integrity-lint`, `publish`), updating
    `.github/workflows/bench.yml` and `site/test/workflow.test.ts:373`
    (respecting `publish/README.md` cutover rules for workflow changes).
- **Verification**:
  - Add unit tests in `runner/test_batch.py` (tail-batch `threads`, diagnostic
    multi-capture batching with incremental `.verified.json` & `--keep-failed`)
    and `runner/test_runner.py` (`host.py` contention detection parity,
    `Link.batch()` no duplicate `qdisc show`, `wait_for_quiet` bound).
  - Record `>= 5` alternating A/B `quest gate` trials (median + range) of
    `just quick --suite voice`, `just quick --suite av`, and `host.py` monitor
    CPU overhead in the PR description.
  - Run `just check` and `just ci`.

## Hosts

- linux - exercises live two-netns runner, host contention monitor, and `quest gate` A/B trials on Linux

## Required

- [Verify and cut over to Voice Epoch 4](/quest/m3/verify-voice-epoch-4.md) - freezes runner and workflow inputs until the rehearsed Voice Epoch 4 cutover completes

## Related

- [Harden capture, resume, and publish verification parity and anti-tamper evidence binding](/quest/m3/harden-runner-publish-verification-parity.md) - sibling `runner/host.py` `verify_log` and verification parity hardening
- [Fix cross-traffic accounting, sink lifecycle, and FlowObserver TCP scaling](/quest/m4/fix-cross-traffic-accounting-and-flow-observer.md) - owns `runner/cross_traffic.py` and `runner/flows.py` `ss`/cBPF scaling
- [Push bench Nix devShell closure to binary cache to eliminate 16-minute cold CI rebuilds](/quest/m9/cache-bench-nix-devshell-in-binary-cache.md) - sibling Nix binary-cache substitution fix (update pushed devShell list if `devShells.upload` is split)
- [Decouple A/V and Voice cache scopes and eliminate redundant pre-push runs](/quest/m9/decouple-suite-cache-scopes-and-drop-all-from-ci.md) - sibling `quest.toml` `dev_shell` and import decoupling
- [Decouple suite release refs and allow 1-seed non-cutover rehearsals](/quest/m9/decouple-suite-release-refs-and-fast-rehearsals.md) - sibling release-ref split and rehearsal workflow
- [Accelerate publish bundle, synthetic fixtures, publisher I/O, and site PR tests toward hardware limits](/quest/m3/accelerate-publish-bundle-synthetic-and-site-tests.md) - owns dropping `ffmpeg-headless` from `devShells.publish`
