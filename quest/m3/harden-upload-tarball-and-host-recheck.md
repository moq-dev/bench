# [S] Reject untrusted tarball links in upload and re-verify host.jsonl contention at publish

## Goal

Close two high-severity trust-boundary gaps between the untrusted `measure`
host and the privileged `upload` job (`AGENTS.md` Rules 5 and 6;
`publish/README.md`): mechanically refuse symlinks, hardlinks, path traversal,
and non-regular files when `upload` unpacks `run.tar.age` and validates bundles,
and re-verify `host.jsonl` host-contention gates (`min_idle_pct`, clock
monotonicity, and the active wait/steal rule) during `publish check`, `publish
upload`, and diagnostic `--resume` rechecks.

## Plan

Grounded in audit of `.github/workflows/bench.yml`, `site/test/workflow.test.ts`,
`publish/run.py`, `publish/voice.py`, `publish/__main__.py`, `runner/bundle.py`,
`runner/host.py`, and `publish/synthetic.py`:

- `publish/README.md` treats the `measure` machine as hostile (it runs
  third-party npm, Go, and Cargo packages) and separates `upload` onto a fresh
  GitHub runner holding `BUNDLE_KEY`, `R2_ACCESS_KEY_ID`, and
  `R2_SECRET_ACCESS_KEY`. Yet:
  1. `.github/workflows/bench.yml:186-187` (`Open the run`) extracts
     `run.tar.age` with plain `tar -x -C "$RUNNER_TEMP/run"` without refusing
     symlinks, hardlinks, absolute paths, `..`, or special files (unlike
     `deploy`'s `Refuse links in the built site`). `publish/run.py:217` even
     notes `host.json` *"could be a link to a file of this machine"*—mitigating
     it only by not quoting the text in errors rather than refusing symlinks.
  2. `runner/bundle.py:102` (`fingerprint()`) checks `file.is_symlink()` on
     leaf evidence files only, NOT on `root`, intermediate directories
     (`<adapter>/<group>/<scenario>/<mode>/<seed>`), `index.json`, or
     `host.json`. `publish/run.py:167` (`complete()`) skips symlinked
     directories because `if not file.is_dir()` follows symlinks.
- Neither `publish/run.py`, `publish/voice.py`, nor `--resume` `recheck()` ever
  re-verifies `host.jsonl` against the epoch's host-contention gate
  (`min_idle_pct`, full-capture monotonic `time_ns`, and wait/steal limits).
  `publish/resources.py:42-48` reads `host.jsonl` only inside the scored window
  to compute `cpu_per_s`/`peak_rss_mb`, and `publish/synthetic.py:185` proves
  the gap by omitting `cpu_s`, `idle_s`, `steal_s`, and `max_wait` completely
  from synthetic `host.jsonl`.

Decided 2026-12-29 (afk, /quest-afk):

- ✅ Reject symlinks, hardlinks, absolute/`..` members, and non-regular files
  at BOTH layers—inside `.github/workflows/bench.yml`'s `Open the run` step
  before writing any file to disk (using Python `tarfile` inspection/extraction
  plus a post-extract `find ! -type f ! -type d` check) AND inside
  `publish/run.py:complete()`, `runner/bundle.py:fingerprint()`, and
  `publish/__main__.py` (`host.json`, `index.json`), while keeping local-only
  `publish preview` symlinks working exclusively in `lay_out()` (rejected:
  rely solely on `tar` flags or only on Python checks).
- ✅ Extract one shared `runner/host.py:verify_log(path, min_idle_pct)`
  validator enforcing the exact contention predicate used by `monitor()` (so
  both current `max_wait` and any 1 Hz steal/outside-CPU rule from
  `quest/m3/simplify-host-monitor.md` stay single-sourced), and update
  `publish/synthetic.py:host_log()` to emit real non-contended `host.jsonl`
  samples rather than exempting synthetic data (rejected: check only
  `min_idle_pct` in `publish` separately from `runner/host.py`; exempt
  synthetic bundles).

Implementation steps:

- **Harden `Open the run` in `.github/workflows/bench.yml` and test it in
  `site/test/workflow.test.ts`**:
  - Replace bare `tar -x -C "$RUNNER_TEMP/run"` in `upload`'s `Open the run`
    step with a strict extraction check (Python `tarfile` reading from stdin
    that refuses any member that is not a regular file or directory—no symlinks,
    hardlinks, FIFOs, devices, absolute paths, or `..` segments—and rejects
    duplicate or escaping target paths before writing, followed by verifying
    `find "$RUNNER_TEMP/run" ! -type f ! -type d` is empty).
  - Add adversarial tests in `site/test/workflow.test.ts` packing a symlinked
    `host.json`, a symlinked seed directory, a hardlink, and a `..` traversal
    member into `run.tar.age` and proving `Open the run` fails loud without
    leaving escaped files.
- **Refuse symlinks and escaping paths in `publish` and `fingerprint()`**
  (`runner/bundle.py`, `publish/run.py`, `publish/__main__.py`):
  - In `publish/__main__.py`, refuse symlinked `args.host` and `args.bundle`
    before reading `host.json` or `index.json`.
  - In `publish/run.py:complete()`, refuse symlinked `root`, `root / "index.json"`,
    and any symlinked directory or non-regular file anywhere under `root`
    (checking `entry.is_symlink()` before `is_dir()`, and confirming
    `path.resolve().is_relative_to(root.resolve())`). Keep `preview` working
    because `lay_out()` creates symlinks only after `preview()` reads source
    diagnostic bundles.
  - In `runner/bundle.py:fingerprint()`, verify `path` itself and every parent
    component up to the bundle root (when supplied) is not a symlink, in
    addition to every leaf evidence file.
- **Add shared `runner/host.py:verify_log(path, min_idle_pct)` and enforce it
  at publish and resume** (`runner/host.py`, `publish/run.py`,
  `publish/voice.py`, `runner/__main__.py`, `runner/voice/run.py`,
  `publish/synthetic.py`):
  - Implement `verify_log(path: Path, min_idle_pct: float)` in `runner/host.py`
    sharing the exact per-sample validation logic with `monitor()`:
    - Non-empty JSONL; strictly increasing integer `time_ns` across the entire
      file (no clock regressions even outside the scored window).
    - Finite non-negative cumulative `cpu_s`, `idle_s`, `steal_s` (monotonic
      across consecutive samples) and `used_bytes`.
    - Sustained saturation check: two consecutive intervals `>= 1 s` below
      `min_idle_pct` raises `ContendedHost`.
    - Active preemption/contention check matching `monitor()` (today:
      `max_wait.wait_ms <= MAX_WAIT_MS`; compatible with updating the single
      shared rule when `quest/m3/simplify-host-monitor.md` switches to 1 Hz
      steal/outside-CPU).
  - Call `host.verify_log(path / "host.jsonl", POLICY["min_idle_pct"])` in
    `publish/run.py:capture()`, `publish/voice.py:capture()`,
    `runner/__main__.py:recheck()`, and `runner/voice/run.py:recheck()`.
  - Update `publish/synthetic.py:host_log()` (shared by `synthetic_voice.py`)
    to emit valid cumulative `cpu_s`, `idle_s`, `steal_s`, `used_bytes`, and
    `max_wait: {"wait_ms": 0}` fields so synthetic bundles pass `verify_log()`
    with zero bypasses.
- **Validation**:
  - Add unit tests in `runner/test_runner.py`, `runner/test_voice.py`,
    `publish/test_publish.py`, and `site/test/workflow.test.ts` covering
    symlinked `host.json`/`index.json`/seed dirs, untrusted tarball links and
    traversals, contended `host.jsonl` rejected by `publish check` / `--resume`
    (both sustained low idle and `max_wait` breach), and clock regression in
    `host.jsonl`.
  - Run `just check` and `just ci`.

## Hosts

- linux - runner host-log verification, publish tests, and `site/test/workflow.test.ts` run on Linux

## Related

- [Unify capture, resume, and publish seed verification across A/V and Voice](/quest/m3/unify-seed-bundle-verification.md) - folds `host.verify_log()` into the unified per-suite `verify_seed()` function
- [Replace the 400 Hz schedstat profiler in runner/host.py with a 1 Hz monitor](/quest/m3/simplify-host-monitor.md) - updates the single shared contention predicate in `runner/host.py`
