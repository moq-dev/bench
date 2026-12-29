# [S] Isolate A/V runner evidence, profile, and adapter environment

## Goal

Ensure A/V adapters are never given `profile.toml`, `warmup_s`/`scored_s`,
runner-owned evidence (`wire_series.jsonl`, `host.jsonl`, `impairment.json`),
or the other role's outputs through their CLI arguments, `argv`, environment,
or passed directories, and prevent stray ambient environment variables or
compilers/bundlers from running during live captures (`AGENTS.md` Rules 2, 4,
and 5) without changing published Epoch 1 A/V evidence schemas. (This closes
all contract-boundary and ambient-env leaks without adding per-role kernel
mount namespaces; host-level untrusted-code isolation stays at the
`bench.yml` secretless `measure` boundary.)

## Plan

Grounded in audit of `runner/transport.py`, `runner/supervisor.py`, and
`runner/test_build.py`:

- Today `runner/transport.py` places `evidence/{profile.toml,host.jsonl,wire_series.jsonl}`
  and `impairment.json` inside `work`, the exact directory passed as
  `--manifest-out work/<role>.json` and `--output-video work/video.y4m` (where
  adapters create tempdirs and `relay.log`). `runner/supervisor.py` checks
  `profile.read_text() != text` only after exit, so any adapter can read
  `work/evidence/profile.toml` (scenario name, seed, step schedule) or mutate
  `wire_series.jsonl` during capture, and `impaired` and `peer` share `work/`.
- `runner/transport.py` passes `warmup_s` and `scored_s` on PID 1's `argv`,
  making them readable from `/proc/1/cmdline` inside the PID namespace.
- `runner/supervisor.py` passes the caller's full ambient `os.environ` into live
  captures, and compiler-during-capture blocking (`runner/test_build.py:built()`)
  is currently test-only instead of enforced by the production runner.

Decided 2026-12-29 (afk, /quest-afk):

- ✅ Physically separate runner-private evidence (`runner_dir`) from per-role
  adapter directories (`work/impaired/`, `work/peer/`), pipe supervisor config
  (`profile.toml`, `warmup_s`, `scored_s`) over stdin instead of `argv`/disk,
  and enforce an allowlisted adapter environment + production compiler-free
  `PATH` trap in `runner/supervisor.py` (rejected: rely on prose rules in
  `AGENTS.md` / `runner/README.md`; keep `evidence/profile.toml` inside `work`
  and only check post-exit checksums; wait until Epoch 2 since this breaks no
  published Epoch 1 schema).
- ✅ Keep existing A/V adapter CLI flags unchanged (`--role`, `--mode`,
  `--control-dir`, `--manifest-out`, `--input-*`, `--output-*`,
  `--timestamps-out`) and point them into each role's disjoint directory so A/V
  adapters require minimal changes (rejected: rewrite A/V adapter CLI flags
  ahead of `m4/runner-owned-netns-anti-bypass.md`).

Implementation steps:

- **Separate runner-private state from disjoint per-role adapter dirs**
  (`runner/transport.py`, `runner/supervisor.py`, `runner/__main__.py`):
  - Create a runner-private directory (e.g. a sibling temp dir or `runner/` dir
    never passed to adapters) holding `profile.toml`, `host.jsonl`,
    `wire_series.jsonl`, `impairment.json`, and `stderr.log`, completely outside
    the adapter directories `work/impaired/` and `work/peer/`.
  - Pass `--manifest-out work/<role>/manifest.json` and, for the receiving role,
    `--output-video`/`--output-audio`/`--timestamps-out` inside `work/<role>/`
    (then move or pass the receiver's media paths to grading cleanly). Keep
    `--control-dir` as the only directory shared between `impaired` and `peer`.
  - Update `runner/supervisor.py`'s `relay.log` failure-dump hook to inspect
    `work/peer/relay.log` (where `peer` writes `relay.log` via
    `args.manifest_out.parent`) rather than `evidence.parent / "relay.log"`.
- **Remove `warmup_s`, `scored_s`, and `profile.toml` from `argv` and adapter
  directories** (`runner/transport.py`, `runner/supervisor.py`):
  - Pass `runner.transport`'s supervisor configuration (`profile_toml`,
    `warmup_s`, `scored_s`, `runner_dir`, role paths) as a single JSON payload
    over stdin from `launch()` (replacing `stdin=subprocess.DEVNULL` with an
    explicit pipe that `runner.transport` reads and closes before spawning
    adapters), leaving `sys.argv` free of scenario, warmup, or duration values.
  - Keep `profile.toml` written inside `runner_dir` (never inside `work/`), and
    retain `ctimes(source)` and `0o444` checks on `source`.
- **Enforce an allowlisted adapter environment and production compiler traps**
  (`runner/supervisor.py`, `runner/netns.py`, `runner/transport.py`):
  - Add shared `clean_env(role_tmp, *, runtimes=())` / `compiler_trap(dir,
    runtimes=())` helpers in `runner/supervisor.py` (reusable by Voice
    isolation) that construct an explicit allowlist environment for adapter
    child processes:
    - Required runtime/Nix paths when present: `BENCH_MOQ_NATIVE`,
      `BENCH_PLAYWRIGHT`, `BENCH_LIVEKIT_CLIENT`, `BENCH_MEDIASOUP_SFU`,
      `BENCH_PULSE_LIB`, `PLAYWRIGHT_BROWSERS_PATH`, `MEDIASOUP_WORKER_BIN`,
      `LD_LIBRARY_PATH`, `SSL_CERT_FILE`, `NIX_SSL_CERT_FILE`,
      `FONTCONFIG_FILE`, `LOCALE_ARCHIVE`.
    - Role-scoped `HOME`, `TMPDIR`, `XDG_RUNTIME_DIR` pointing inside that
      role's own scratch directory, plus deterministic `TZ=UTC`,
      `LC_ALL=C.UTF-8`, `NO_COLOR=1`, `PYTHONNOUSERSITE=1`.
    - Scrub ambient `MOQ_*`, `HTTP_PROXY`, `HTTPS_PROXY`, `ALL_PROXY`,
      `NO_PROXY`, `NODE_OPTIONS`, `RUST_LOG`, `GOMAXPROCS`, `GODEBUG`,
      `TOKIO_WORKER_THREADS`, `SSLKEYLOGFILE`, and any other undeclared vars.
    - Prepend a runner-managed trap directory onto `PATH` (and set
      `ESBUILD_BINARY_PATH` to the trap) blocking `{"bun", "cargo", "cc",
      "esbuild", "go", "npm", "npx", "rustc"}` during live captures (recording
      any invocation to a runner-private file and failing the capture loud even
      if an adapter ignores a non-zero exit code, promoting
      `runner/test_build.py:built()`'s guarantee into every real capture).
  - Keep test fixtures (`runner/fixtures/av`) working cleanly without widening
    the production allowlist (e.g., pass `AV_FIXTURE` via an explicit test-only
    hook or fixture file in `source/`).
- **Update tests and add adversarial isolation coverage**:
  - Update existing tests that read `work / "evidence/..."` or
    `work / "relay.log"` directly (`runner/test_runner.py`,
    `adapters/moq-native/test_adapter.py`).
  - Add adversarial tests in `runner/test_runner.py` proving `profile.toml`,
    `wire_series.jsonl`, `host.jsonl`, `warmup_s`/`scored_s`, and the other
    role's manifest are absent from every directory passed to an A/V adapter
    and from `/proc/1/cmdline`, that ambient `MOQ_*`/`HTTP_PROXY`/`NODE_OPTIONS`
    do not reach the adapter, and that invoking `go`/`cc`/`esbuild` during
    capture fails loud.
  - Run `just check` and `just ci`.

## Hosts

- linux - two-netns A/V supervision, `/proc/1/cmdline`, and live adapter tests run on Linux

## Related

- [Isolate Voice runner evidence, remove corpus.json from adapters, and pass direct WAVs](/quest/m3/isolate-voice-runner-boundary.md) - shares `runner/supervisor.py`'s allowlisted env and compiler-trap helpers for Voice
- [Move L3/L4 socket anti-bypass into runner/netns.py and unify A/V and Voice supervision](/quest/m4/runner-owned-netns-anti-bypass.md) - builds on the isolated supervisor boundary in Epoch 2
- [Make quick a true ~5-minute diagnostic loop with cached inputs and multi-core grading](/quest/m3/fast-quick-inner-loop.md) - touches `runner/transport.py` and `runner/supervisor.py` for stamped-input caching
