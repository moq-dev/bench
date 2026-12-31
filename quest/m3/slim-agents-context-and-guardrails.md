# [S] Slim AGENTS.md context and replace prose rules with mechanical guards

## Goal

Cut always-loaded root `AGENTS.md` by ~60% (removing temporary Epoch 3/4
transition caveats, `quest context` duplicates, and migration-era bullets),
convert zero-exception prose rules and recurring operational traps into
mechanical PR checks and self-explaining CLI/recipe guards, add tiny
path-scoped `adapters/AGENTS.md` and `grader/AGENTS.md` files for remaining
situational judgment rules, and trim stateful milestone lines from `VISION.md`.

Boundaries:

- Preserve every `AGENTS.md` Anti-Tamper Rule 1–8 invariant and rule number
  with zero weakening.
- Do not duplicate work already owned by existing `m3` quests:
  `adapters/test_integrity_lint.py` Rule 3 `FIELDS` expansion and Rule 8 scans
  stay in [Harden A/V adapters, shared Chromium/WAV framing, and Rule 3/8
  integrity lints](/quest/m3/harden-av-adapters-and-integrity-lints.md);
  `test_cache.py` CLI-wrapper tracing and `flake.nix` `devShells.publish`
  `moq-modules` guard stay in [Fix publish macOS portability, Worker range/HEAD
  gating, and cache-scope
  blind spots](/quest/m3/fix-publish-macos-worker-and-cache-scopes.md); and
  `profiles/LOCK.json` schema locking stays in [Lock published schemas and
  unify grader registries](/quest/m3/lock-published-schemas-and-unify-grader-registries.md).
- Leave subsystem `README.md` files untouched (currently edited by Voice Epoch
  4 cutover PR `#339`) and leave generated `.agents/skills` / `.claude/skills`
  shims untouched (managed upstream in `kixel-ai/quest`).

## Plan

Decided 2026-12-31 (maintainer, `/quest-plan` from cross-host transcript and PR
`#298`–`#347` audit):

- ✅ Slim root `AGENTS.md` (~60% cut), add path-scoped `adapters/AGENTS.md` and
  `grader/AGENTS.md`, trim stateful `VISION.md` lines, and move the `openh264`
  rationale to `flake.nix` (rejected: keeping all rules in root `AGENTS.md`
  with no nested files; leaving `AGENTS.md`/`VISION.md` unchanged; dropping).
- ✅ Convert every enforceable prose rule and recurring operational trap into a
  mechanical PR check or self-explaining CLI/recipe guard, deleting the
  replaced prose from `AGENTS.md` rather than keeping or adding rules in
  context (rejected: keeping prose rules without mechanical enforcement;
  skipping the mechanical checks).
- ✅ Scope the approved context refactor and non-overlapping mechanical guards
  into one independently landable `[S]` quest in `quest/m3/` without
  overlapping PR `#345` quests or PR `#339`'s `README.md` edits (rejected:
  applying inline before planning; splitting into multiple `[XS]` quests).

Implementation steps:

- **Mechanical guards first (replacing prose and operational traps)**:
  - **No new Rust/Cargo crates (`test_cache.py`)**: add a `unittest` check in
    `test_cache.py` (whose `[tests.cache-scopes]` in `quest.toml:19` already
    watches `**/Cargo.toml` repo-wide) asserting
    `{p for p in FILES if p.name == "Cargo.toml"} <= ({Path("adapters/voice-moq-native/Cargo.toml")} if (ROOT / "quest/m4/retire-voice-moq-native-crate.md").is_file() else set())`.
    Update `quest/m4/retire-voice-moq-native-crate.md:61-62` to replace *"plus
    the Cargo/Rust dev-shell note in `AGENTS.md`"* with verifying the
    `test_cache.py` Cargo guard now enforces zero `Cargo.toml` files.
  - **Pure-Rust `kodecs-h264`, no `openh264` in Nix `moq` (`flake.nix`,
    `test_cache.py`, `quest.toml`)**: move the one-line rationale (*pure-Rust
    `kodecs-h264-encode` on GPU-less hosts; do not add `openh264` to the Nix
    `moq` binary*) into the comment at `flake.nix:71`, add `"flake.nix"` to
    `[tests.cache-scopes]` `paths` in `quest.toml:19`, and add a check in
    `test_cache.py` verifying `flake.nix` enables `"kodecs-h264-encode"` and
    contains no `openh264` reference.
  - **No `/tmp/moq-bench.lock` collisions in gate-tier adapter live tests
    (`test_cache.py`)**: add a check in `test_cache.py` over every
    `tier == "gate"` task in `quest.toml` whose entry test lives under
    `adapters/`:
    1. Require `pass` to include `"BENCH_LIVE_SLOTS_BROWSER"` or
       `"BENCH_LIVE_SLOTS_NATIVE"`, and require `adapters/live_slots.py` in the
       task's resolved dependency graph.
    2. AST-scan each Python test module (and direct `adapters/` test helpers)
       reached by those gate tasks and fail if any imports `runner.__main__` or
       `runner.voice.__main__`, calls `exclusive()`, or invokes a subprocess
       with `"-m", "runner"` or `"-m", "runner.voice"` (excluding `--help`),
       pointing the failure message at `transport.capture()` /
       `adapters/voice_live.py` + `adapters/live_slots.py`.
    Add unit tests in `test_cache.py` exercising both passing and failing cases
    for all three new guards.
  - **Track nested `**/AGENTS.md` files (`quest.toml`, `test_cache.py`)**:
    update `[tests.quest-check]` (`quest.toml:25`) and `[tests.cache-scopes]`
    (`quest.toml:19`) `paths` to include `"**/AGENTS.md"`, and update
    `runtime_inputs("quest-check")` in `test_cache.py:135` to yield every
    tracked `AGENTS.md` in `FILES`.
  - **Linux-only `just ci` fail-fast & `ContendedHost` hint (`justfile`)**:
    update `justfile:55-57`'s `ci` recipe to check `uname -s == Linux` up front
    and fail immediately on non-Linux hosts with a clear one-line message
    (*`just ci` runs Linux netns/netem gate suites; run `just check` locally or
    run `just ci` on a Linux host*) instead of crashing mid-run on
    `os.timerfd_settime`. On Linux, if `quest test --tier gate --all` exits
    non-zero while `BENCH_LIVE_SLOTS_BROWSER` and `BENCH_LIVE_SLOTS_NATIVE` are
    unset, print a one-line stderr hint recommending
    `BENCH_LIVE_SLOTS_BROWSER=1 BENCH_LIVE_SLOTS_NATIVE=1 quest gate just ci`
    (never waiving `just ci` on contention) while preserving the exact exit
    code. Keep `runner/host.py` `ContendedHost` exception text unchanged so
    uploaded `contention_reruns` logs are unaffected.
  - **Non-`x86_64` calibration reminder (`grader/voice-calibrate`)**: in the
    4-line `grader/voice-calibrate` wrapper, when `--verify` is passed on a
    non-`x86_64` host (`uname -m != x86_64`), print a one-line stderr note
    reminding the caller to also verify on `x86_64-linux` before merging Voice
    policy, pilot, or calibrator changes (keeping `--help` and stdout tables
    clean).
- **Slim root `AGENTS.md` (~829 words → ~300–340 words)**:
  - Keep `Anti-Tamper & Benchmark Integrity Rules (Required)` numbered 1–8
    (preserving every rule number cited across quests, tests, and reviews),
    distilled to one crisp, timeless sentence per rule:
    - Strip temporary Voice Epoch 3 vs. Epoch 4 rebind and Clean-gate caveats
      from Rules 2 and 4 (`AGENTS.md:10,12`).
    - Strip verbose `adapter.json` field enumerations from Rule 3
      (`AGENTS.md:11`) and already-linted ban enumerations from Rule 8
      (`AGENTS.md:16`), keeping the core invariants.
  - Delete `## Engineering & Verification Discipline` prose duplicating `quest
    context` (`AGENTS.md:20,22,23`) and delete the now-mechanically-enforced
    `openh264` and `Rust/Cargo` prose bullets (`AGENTS.md:28-29`).
  - Consolidate the remaining lasting repo-specific operational rules into
    `## Development` (3–4 short bullets):
    - Keep capture, `--resume`, and `publish` verification on one shared
      fail-closed path; stage and rehearse new epochs before cutover
      (`release/bench` only fast-forwards to `main` commits with green `just
      ci` and default rehearsals of every cron-enabled suite, per
      `publish/README.md`).
    - Consume `moq` and `moq-relay` from the pinned `moq` Nix flake input.
    - Run `just check` (PR tier) and `just ci` (Linux gate tier; never waive on
      host contention) before pushing.
  - Keep the two-line Quests footer (`AGENTS.md:32-33`) intact.
- **Add tiny path-scoped nested `AGENTS.md` files** (situational judgment rules
  only; ~6–10 lines each—do not repeat anything mechanically enforced):
  - `adapters/AGENTS.md`: runtime-observed `adapter.json` discipline (software
    codecs only, `null` for unsupported bounds, never echo CLI args; link
    `runner/README.md#adapter-contract` and
    `runner/voice/README.md#adapter-contract`) and upstream-first / shrinking
    `adapters/integrity_allowlist.json` discipline (`moq-dev/moq`,
    `moq-dev/kodecs`).
  - `grader/AGENTS.md`: published epochs stay immutable (`test_epochs.py` /
    `profiles/LOCK.json`; gate formula fixes to a staged epoch and back new
    scorer logic with randomized ground-truth oracles), `BENCH_AV_EPOCH` /
    `BENCH_VOICE_EPOCH` are import-time process globals (multi-epoch tests need
    separate processes), and Voice policy/pilot/calibrator changes must verify
    on `x86_64-linux` (not `aarch64-linux` alone) before merge.
- **Trim stateful milestone lines in `VISION.md`**:
  - Replace the dated *"Publish A/V Epoch 1 and Voice Epoch 4 cleanly on our
    dedicated benchmark host first"* phrase at `VISION.md:17` with timeless
    wording, and drop the temporary *"retire `voice-moq-native` onto the stock
    `moq` CLI"* quest reference at `VISION.md:25` while keeping the timeless
    thin-adapter anti-goal.
- **Validation**:
  - Run `quest check`, `just check` (exercising `cache-scopes`, `quest-check`,
    `integrity-lint`, `voice-corpus`, `bundle`, `publish`, `site`,
    `chromium-webtransport`), and `just ci` on Linux.
  - Verify `grader/voice-calibrate --help` produces no stderr noise and verify
    `just ci`'s non-Linux guard and non-zero stderr hint behavior.

## Hosts

- linux - full `just ci` gate validation (including `flake.nix`-affected
  browser/live checks) runs on Linux

## Related

- [Harden A/V adapters, shared Chromium/WAV framing, and Rule 3/8 integrity lints](/quest/m3/harden-av-adapters-and-integrity-lints.md) - owns `adapters/test_integrity_lint.py` Rule 3 `FIELDS` and Rule 8 blind-spot expansion
- [Fix publish macOS portability, Worker range/HEAD gating, and cache-scope blind spots](/quest/m3/fix-publish-macos-worker-and-cache-scopes.md) - sibling `test_cache.py` and `flake.nix` hardening
- [Retire adapters/voice-moq-native into stock moq CLI and drop Cargo from flake.nix](/quest/m4/retire-voice-moq-native-crate.md) - updates its step referencing the deleted `AGENTS.md` Cargo bullet
- [Prune Voice Epoch 3 execution compatibility branches after Epoch 4 cutover](/quest/m3/prune-voice-epoch-3-compat.md) - deletes the Epoch 3 compat code whose temporary caveats are removed from `AGENTS.md`
