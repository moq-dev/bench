# [S] Fuzz unified verify_seed(), publish/unpack.py, and host/registry validators

## Goal

Add a deterministic mutation-fuzzing suite (`publish/test_verify_fuzz.py`)
proving that the unified A/V and Voice `verify_seed()` pipelines,
`publish/unpack.py`, `grader/voice/registry.py`, and `runner/host.py:verify_log()`
fail closed with explicit `ValueError` rejections—never passing silently or
crashing with unhandled errors—under arbitrary corrupted, missing, extra,
type-confused, symlinked, hardlinked, or counter-tampered evidence bundles.

## Plan

Decided 2026-12-29 (maintainer, `/quest-plan`):

- ✅ Split `verify_seed()` / `unpack.py` / registry / host-log fuzzing into its
  own `[S]` quest gated on unified `verify_seed()` (`#272`) and fail-closed
  grading + `profiles/LOCK.json` (`#276`) so it exercises the final canonical
  verification surface directly rather than legacy duplicated validators
  (rejected: fuzz legacy `accept()`/`recheck()`/`publish` separately before
  unification).

Implementation steps:

- **Bundle mutation fuzzer (`publish/test_verify_fuzz.py`, PR tier)**:
  - Build minimal valid A/V and Voice seed directories via
    `publish/synthetic.py` and `publish/synthetic_voice.py` (confirming both
    pass `verify_seed()` unmodified).
  - Run deterministic seeded mutations across every required evidence file
    (`profile.toml`, `adapter.json`, `impairment.report.json`, `backend.json`,
    `presentation.json`, `report.json`, `host.jsonl`, `wire_series.jsonl`,
    `wire_bytes_series.jsonl`, `timeline.jsonl`, `voice-timeline.jsonl`,
    `reply-timeline.jsonl`, `transcript.json`):
    - Drop each required key; inject unexpected keys; mutate scalar/dict/list
      values to `None`, `NaN`, `Inf`, booleans-as-ints, negative numbers, wrong
      types, or empty strings.
    - Swap role-owned manifest fields between `impaired`/`peer` or
      `caller`/`agent`, perturb wire/qdisc byte counters below the `>= 50%`
      anti-bypass floor or out of monotonic order, and break timeline/report
      consistency.
    - Replace regular evidence files with symlinks, hardlinks (`nlink > 1`),
      directories, or stray extra files.
  - Assert every mutation fails closed with `ValueError` across `verify_seed()`
    (never returning accepted hashes and never leaking unhandled `KeyError`,
    `TypeError`, `AttributeError`, or `ZeroDivisionError`).
- **Tarball & extractor fuzzer (`publish/unpack.py`)**:
  - Generate randomized malicious tar streams (relative `../` traversal,
    leading `/`, duplicate member paths, symlinks, hardlinks, FIFOs,
    char/block devices, truncated archives, trailing non-zero garbage,
    unexpected top-level folders, missing `host.json`, or files before parent
    directories) and assert `publish/unpack.py`'s two-pass inspect-then-extract
    sequence (`unpack(stream, None)` before `unpack(stream, dest)`, matching
    `.github/workflows/bench.yml`) rejects every invalid stream with zero files
    written on disk.
- **Registry, epoch-lock, and host-log fuzzing**:
  - Mutate `profiles/voice/{epochs,schema}.toml`, `profiles/LOCK.json` digests,
    and `host.jsonl` rows (non-monotonic clocks, negative CPU deltas, low idle,
    missing role roots, unexpected NaN/Inf fields) and verify fail-closed
    `ValueError` rejection in `grader/voice/registry.py`, `test_epochs.py`, and
    `runner/host.py:verify_log()`.
- **Fix any fail-open or unhandled crash uncovered**: harden the exact
  validator in the same PR so `verify_seed()`, `unpack.py`, `registry.py`, and
  `host.verify_log()` always raise `ValueError` cleanly.
- **Register in `quest.toml` & validate**:
  - Add `[tests.verify-fuzz]` (`tier = "pr"`, `dev_shell = "publish"`) to
    `quest.toml`, verify `test_cache.py`, and run `just check` and `just ci`.

## Required

- [Unify capture, resume, and publish seed verification across A/V and Voice](/quest/m3/unify-seed-bundle-verification.md) - introduces the canonical `verify_seed()` entrypoints fuzzed here
- [Make Voice grading fail-closed, stamp A/V atomically, and lock published epochs](/quest/m3/fail-closed-grader-and-epoch-locks.md) - lands fail-closed Voice grading and `profiles/LOCK.json`

## Hosts

- linux - runs A/V and Voice `verify_seed()`, `unpack.py`, and `host.verify_log()` fuzz tests

## Related

- [Add property-based and metamorphic ground-truth oracles for graders and netem](/quest/m3/grader-metamorphic-oracles.md) - sibling grader and netem mathematical oracle suite
