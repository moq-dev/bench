# [S] Make quick a true ~5-minute diagnostic loop with cached inputs and multi-core grading

## Goal

Eliminate redundant builds, multi-GB input re-stamping, and forced
single-threaded A/V grading in `runner/quick.py`, `runner/__main__.py`,
`runner/voice/run.py`, and `runner/batch.py` so `just quick` runs in one
batched pass per suite, reuses digest-verified cached stamped fixtures, scales
grader threads to available cores, and emits neutral machine-readable
`quick.json` summaries for agents and PR workflows.

## Plan

Decided 2026-12-28 (maintainer, `/quest-plan`):

- ✅ Scope the fast daily inner-loop speedup as an unblocked `[S]` quest in
  `quest/m3/` with zero schema changes to published Epoch 1 artifacts
  (rejected: defer behind `m1/site-and-schedule.md`; drop).

Implementation steps:

- **Make runner selectors repeatable** (`runner/__main__.py`,
  `runner/voice/run.py`):
  - Allow repeatable `--adapter`, `--scenario` (A/V), and `--profile` (Voice)
    so a multi-cell diagnostic subset runs inside one `exclusive()` /
    `staged()` invocation instead of an N×M outer loop.
  - Keep Clean baseline auto-inclusion and `Diagnostic` receipt/resume
    verification unchanged (`AGENTS.md` Rules 4–5).
- **Rewrite `runner/quick.py` as a single-invocation preset**:
  - Replace the nested `for adapter: for scenario:` loops in `_run_av` and
    `_run_voice` with one batched `av_runner.run(...)` and one batched
    `voice_runner.run_voice(...)` call so `build()` and fixture stamping run
    once per suite instead of up to 14 times.
  - Emit a machine-readable `quick.json` beside the terminal table with plain
    `{ old, new, delta }` values for `--compare`—never applying
    `publish/diff.py:shift()` or `improvement`/`regression` verdict labels to
    single-seed runs (`AGENTS.md` Rule 7).
- **Cache digest-verified stamped inputs under `$BENCH_CACHE_DIR/stamped/`**:
  - Key stamped A/V Y4M/WAV and Voice WAV directories by a deterministic hash
    of the pinned corpus manifest, stamper code/constants, and requested
    durations, storing per-file SHA-256 digests in the cache entry manifest.
  - Verify every cached file's SHA-256 digest on every cache hit (matching
    `grader/stamp.py:fetch()`), keep `0444` permissions and
    `runner/supervisor.py`'s `ctimes()` check during capture, and immediately
    evict the cache entry if `verify_inputs()` ever detects tampering
    (`AGENTS.md` Rule 4).
- **Scale diagnostic grader threads (`runner/batch.py`)**:
  - Replace hardcoded `"--threads", "1"` in `measure()` with
    `max(1, physical_cores // workers)` so `workers == 1` diagnostic runs
    (`just smoke`, `just quick`) use available cores for FFmpeg/VMAF/ViSQOL
    without over-subscribing parallel matrix grading batches.
- **Validation**:
  - Add unit tests in `runner/test_runner.py`, `runner/test_batch.py`, and
    `runner/test_voice.py` covering repeatable CLI selectors, stamped-cache
    SHA-256 verification and eviction on tamper, dynamic `--threads`, and
    neutral `quick.json` `{ old, new, delta }` output.
  - Measure wall-clock time on an 8-core Linux host before/after and confirm
    single-adapter `just quick` (165 s real-time A/V capture + 4 Voice calls +
    multi-core grading) lands near the ~5-minute `VISION.md` target, with
    `just quick --baseline` (two adapters, ~330 s real-time A/V capture + 8
    Voice calls) bounded tightly by real-time capture duration (~8–9 minutes).
  - Run `just check` and `just ci`.

## Hosts

- linux - two-netns netem quick loop and multi-core grading timing run on Linux

## Related

- [Fix local MoQ flake override, versioned CLI metrics, and cached JS builds](/quest/m3/moq-override-and-js-build.md) - complements this by eliminating redundant `moq-js-build` rebuilds and unblocking local `--override-input moq`
- [Retire adapters/voice-moq-native into stock moq CLI and drop Cargo from flake.nix](/quest/m3/retire-voice-moq-native-crate.md) - removes the `_check_native_override` restriction in `runner/quick.py`
