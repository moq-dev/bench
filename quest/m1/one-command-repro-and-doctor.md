# [M] Add one-command repro CLI, preflight doctor, and quest-free just recipes

## Goal

Enable any external Linux engineer to verify host readiness, prefetch pinned
assets, and run selective local benchmark checks from a fresh clone with one
command inside `nix develop` (requiring zero `quest` installation), while
failing fast with clear prerequisites on macOS and Linux kernels older than
6.13.

## Plan

Decided 2026-12-25 (maintainer, `/quest-plan`):

- ✅ Provide native-Linux-only preflight `doctor`, corpus `prefetch`, selective
  diagnostic flags, permission-safe host-wide lock handling, `quest`-free `just`
  recipes, and explicit Darwin/old-kernel fail-fast guidance (rejected: bundle
  a NixOS/QEMU VM image in `flake.nix`, to avoid maintaining a heavy VM +
  scratch-disk recipe; split the lock per user or environment, which would
  break host-wide mutual exclusion under `AGENTS.md` Rule 5).
- ✅ Keep full published runs strictly all-or-nothing and no-retry (`AGENTS.md`
  Rule 5); any selective flag (`--suite`, `--mode`, `--seed`, `--keep-failed`)
  remains diagnostic-only and omits `index.json`.
- ✅ Require `/quest/m0/harness-diagnostics-and-voice-blindness.md` under
  `## Required` because Step 2 delegates `--suite`, `--mode`, `--seed`,
  `--keep-failed`, and `--resume` to it while Step 3's `just smoke` recipe and
  repro docs invoke those flags (rejected: leave under `## Related` and risk
  parallel dispatch implementing `just smoke` before those flags exist).

Implementation steps:

1. **Add `python3 -m runner doctor` and `python3 -m runner prefetch`**:
   - Add a `doctor` mode/subcommand (reachable as `python3 -m runner doctor` or
     `python3 -m runner.doctor`) that checks and prints actionable diagnostics
     for: Linux kernel `>= 6.13`, `iproute2 tc >= 6.7`, unprivileged user
     namespaces (`unshare -Urmn`, noting Ubuntu's
     `kernel.apparmor_restrict_unprivileged_userns`), `/proc/self/schedstat`
     (while `runner/host.py` still requires it), free disk and available RAM
     against `runner/batch.py`'s 7 GB / 2 GB per physical core requirement
     (warning if target output path sits on `tmpfs`), and a note if NTP
     wall-clock stepping could trip `moq-native`.
   - Add `python3 -m runner prefetch [--suite av|voice|all] [--cache DIR]` that
     downloads and SHA-256-verifies the A/V corpus (`grader/stamp.py`), the 11
     Voice assets, and the pinned Parakeet ONNX model (`grader/voice/model.py`)
     so subsequent captures run fully offline.

2. **Add cache passthrough and permission-safe host lock**:
   - Support `--cache <DIR>` and `BENCH_CACHE_DIR` across `runner/__main__.py`,
     `runner/voice/run.py`, `grader/stamp.py`, and `grader/voice/model.py`
     (defaulting to `$XDG_CACHE_HOME/moq-bench` or `~/.cache/moq-bench`).
   - Selective diagnostic flags (`--suite`, `--mode`, `--seed`, `--keep-failed`,
     `--resume`) are owned by
     [Add diagnostic runner flags, typed VoiceRow, and Voice black-box blindness](/quest/m0/harness-diagnostics-and-voice-blindness.md)
     so all diagnostic CLI flags land once with one interface; reuse them in
     the `just` recipes and README below.
   - Keep the single fixed host-wide lock path `LOCK = Path("/tmp/moq-bench.lock")`
     in `runner/host.py` so every user and service on the host shares one
     mutual-exclusion lock (`AGENTS.md` Rule 5), and fix multi-user
     `fs.protected_regular=2` `EACCES` directly: first open an existing lock
     read-only without `O_CREAT` (`os.O_RDONLY | os.O_NOFOLLOW`), and only on
     `FileNotFoundError` create it with
     `os.O_RDONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW` followed by
     `os.fchmod(fd, 0o644)` (so a restrictive umask never locks out other
     users), retrying plain `os.O_RDONLY | os.O_NOFOLLOW` on `FileExistsError`.

3. **Add `quest`-free external recipes and Darwin fail-fast messaging**:
   - Add `just doctor`, `just prefetch`, `just smoke`, `just av`, `just voice`,
     and `just site` recipes to `justfile` invoking `python3 -m runner`,
     `python3 -m runner.voice`, `python3 -m publish`, and `bun` directly inside
     `nix develop` without requiring `quest`, while keeping `just check`,
     `just ci`, and `just voice-verify` on `quest test`.
   - In `flake.nix`'s `shellHook`, print a clear notice on non-Linux hosts
     (`aarch64-darwin`) explaining that `runner` requires Linux `>= 6.13`
     while `site`, `publish`, and non-netem unit tests run locally.
   - Update `README.md` and `runner/README.md` with a concise "Reproduce in one
     command" section (including `nix develop --command just doctor` and
     `nix develop --command just smoke`).

4. **Verify**:
   - Add unit tests in `runner/test_runner.py`, `runner/test_batch.py`, and
     `runner/test_voice.py` covering `doctor`, `--cache`/`BENCH_CACHE_DIR`, and
     permission-safe host-wide `exclusive()` lock opening (existing file opened
     without `O_CREAT`, creation race retry, and `0o644` mode under a `0o077`
     umask).
   - Run `just check` and `just ci`.

## Hosts

- linux - netns `doctor` and runner tests run on Linux

## Required

- [Add diagnostic runner flags, typed VoiceRow, and Voice black-box blindness](/quest/m0/harness-diagnostics-and-voice-blindness.md) - supplies `--suite`, `--mode`, `--seed`, `--keep-failed`, and `--resume` used by `just smoke` and the repro docs

## Related

- [Bundle LiveKit and mediasoup JS dependencies in Nix](/quest/m1/nix-bundle-sfu-js.md) - removes the manual `npm ci`/`bun install` step so `just smoke` works out of the box
- [Replace the 400 Hz schedstat profiler in runner/host.py with a 1 Hz monitor](/quest/m0/simplify-host-monitor.md) - updates `doctor`'s `schedstat` check once removed
