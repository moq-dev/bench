# [S] Slim AGENTS.md context and replace prose rules with mechanical guards

## Goal

Slim always-loaded root `AGENTS.md` by removing temporary Epoch 3/4 transition
caveats, `quest context` duplicates, redundant field/lint enumerations, and
migration-era bullets; convert zero-exception prose rules and recurring
operational traps into mechanical PR checks and self-explaining CLI/recipe
guards; add tiny path-scoped `adapters/AGENTS.md` and `grader/AGENTS.md` files
(with `@AGENTS.md` `CLAUDE.md` shims) for remaining situational judgment rules;
and trim stateful milestone lines from `VISION.md`.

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

- ✅ Slim root `AGENTS.md`, add path-scoped `adapters/AGENTS.md` and
  `grader/AGENTS.md` (with sibling `CLAUDE.md` `@AGENTS.md` shims), trim
  stateful `VISION.md` lines, and move the `openh264` rationale to `flake.nix`
  (rejected: keeping all rules in root `AGENTS.md` with no nested files;
  leaving `AGENTS.md`/`VISION.md` unchanged; dropping).
- ✅ Convert every enforceable prose rule and recurring operational trap into a
  mechanical PR check or self-explaining CLI/recipe guard, deleting the
  replaced prose from `AGENTS.md` rather than keeping or adding rules in
  context (rejected: keeping prose rules without mechanical enforcement;
  skipping the mechanical checks).
- ✅ Scope the approved context refactor and non-overlapping mechanical guards
  into one independently landable `[S]` quest in `quest/m3/`, held behind
  [Verify and cut over to Voice Epoch 4](/quest/m3/verify-voice-epoch-4.md) so
  Epoch 3 caveats and `grader/voice-calibrate` are not changed while Voice
  Epoch 3 is still active (rejected: applying inline now; splitting into
  multiple `[XS]` quests).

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
    `test_cache.py` that strips `#` comments from `flake.nix` before verifying
    non-comment code enables `"kodecs-h264-encode"` and contains no `openh264`
    reference (so the rationale comment itself passes cleanly).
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
  - **Track nested `**/AGENTS.md` and `**/CLAUDE.md` shims (`quest.toml`,
    `test_cache.py`)**: update `[tests.quest-check]` (`quest.toml:25`) and
    `[tests.cache-scopes]` (`quest.toml:19`) `paths` to include
    `"**/AGENTS.md"` and `"**/CLAUDE.md"`, update `runtime_inputs("quest-check")`
    in `test_cache.py:135` to yield every tracked `AGENTS.md` and `CLAUDE.md`
    in `FILES`, and add a check in `test_cache.py` verifying every tracked
    `AGENTS.md` has a sibling `CLAUDE.md` whose trimmed content is `@AGENTS.md`
    so Claude Code always auto-loads nested rules.
  - Add unit tests in `test_cache.py` exercising both passing and failing cases
    for all four new checks (new `Cargo.toml`, uncommented `openh264` vs.
    commented rationale in `flake.nix`, gate adapter test missing
    `BENCH_LIVE_SLOTS_*` or invoking `-m runner` / `exclusive()`, and missing
    or mismatched sibling `CLAUDE.md`).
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
- **Slim root `AGENTS.md` without losing any Rule 1–8 invariant**:
  - Keep `Anti-Tamper & Benchmark Integrity Rules (Required)` numbered 1–8
    (preserving every rule number cited across quests, tests, and reviews).
    Tighten wording by removing only temporary Epoch 3/4 caveats, field-list
    enumerations, and already-linted ban lists—never drop an invariant:
    1. Keep H.264 + Opus via each stack's built-in CC/adaptation (single
       adaptive encoder for direct/P2P; idiomatic simulcast/ABR ladder for
       SFUs/relays), audio-only Opus for Voice (`ws-pcm16` raw 24 kHz mono
       PCM16 only), and no custom frame droppers, resolution downgraders, or
       pacing hacks.
    2. Keep separate unprivileged Linux netns + `veth` + `tc netem` for UDP and
       TCP, `impairment.report.json` raw kernel counters proving bidirectional
       traffic, kernel seed readback, in-place profile steps while media
       flowed, `>= 50%` media-only encoded byte floor, and kernel-verified NAT
       IP rotation; drop the temporary Epoch 3 vs. Epoch 4 rebind clause
       (`AGENTS.md:10`, documented in `runner/voice/README.md`).
    3. Keep live runtime-observed `adapter.json` only (`null` for unsupported
       bounds, never hardcoded constants or echoed CLI args) and fail-closed on
       mismatch or silent fallback; move the 9-field enumeration (`AGENTS.md:11`)
       to `adapters/AGENTS.md` / `runner/README.md`.
    4. Keep uniform black-box boundary (only shared harness stamps/grades),
       epoch-declared A/V warmup hidden from adapters (cold start as `startup`),
       and Clean gates enforcing objective capture integrity only—never
       subjective latency, cadence, or lip-sync preferences; drop the
       temporary Epoch 3 `cell.profile == "clean"` caveat (`AGENTS.md:12`).
    5. Keep `>= 3` deterministic seeds (median + IQR/range), exclusive host
       lock with contention voiding, and whole-matrix atomic publication (never
       partial runs or mixed epochs).
    6. Keep staged-epoch `SCHEMA_VERSION` iteration vs. forever-immutable
       published epochs (profiles and grader formulas), mandatory pairing of
       conditional perceptual scores (VMAF, ViSQOL, DNSMOS, AECMOS) with
       coverage, freeze/silence, and bitrate context—and WER with speech
       coverage, turn delay, and trailing loss—in machine-readable outputs,
       detail tables, and cell drill-downs (allowing human-facing overview
       views on `bench.moq.dev` to use clean headline numbers with progressive
       disclosure while flagging degraded delivery/interruption inline), and
       raw receipts + playable MP4/WAV evidence surfaced with visual stills and
       audio waveforms per cell.
    7. Keep human-scannable visual severity cues alongside inline images,
       video, and audio (never letting a conditional metric's cue appear more
       favorable than its completeness/interruption companions) while
       forbidding opaque composite scores or declared overall winners without
       human studies and keeping full paired frontiers and raw evidence one
       click away.
    8. Keep thin adapters over shipped CLIs/SDKs with no bespoke media
       pipelines, jitter buffers, reconnect loops, scrapers, or monkey-patches,
       landing missing capabilities upstream in `moq-dev/moq` or
       `moq-dev/kodecs`; let `adapters/test_integrity_lint.py` and
       `adapters/AGENTS.md` hold the specific banned-pattern list.
  - Delete `## Engineering & Verification Discipline` prose duplicating `quest
    context` (`AGENTS.md:20,22,23`) and delete the now-mechanically-enforced
    `openh264` and `Rust/Cargo` prose bullets (`AGENTS.md:28-29`).
  - Consolidate the remaining lasting repo-specific operational rules into
    `## Development` (3 short bullets):
    - Keep capture, `--resume`, and `publish` verification on one shared
      fail-closed path; stage and rehearse new epochs before cutover
      (`release/bench` only fast-forwards to `main` commits with green `just
      ci` and default rehearsals of every cron-enabled suite, per
      `publish/README.md`).
    - Consume `moq` and `moq-relay` from the pinned `moq` Nix flake input.
    - Run `just check` (PR tier) and `just ci` (Linux gate tier; never waive on
      host contention) before pushing.
  - Keep the two-line Quests footer (`AGENTS.md:32-33`) intact.
- **Add tiny path-scoped nested `AGENTS.md` + `CLAUDE.md` pairs** (situational
  judgment rules only; ~6–10 lines each—do not repeat anything mechanically
  enforced):
  - `adapters/AGENTS.md` + `adapters/CLAUDE.md` (`@AGENTS.md`): runtime-observed
    `adapter.json` discipline (software codecs only, `null` for unsupported
    bounds, never echo CLI args; link `runner/README.md#adapter-contract` and
    `runner/voice/README.md#adapter-contract`) and upstream-first / shrinking
    `adapters/integrity_allowlist.json` discipline (`moq-dev/moq`,
    `moq-dev/kodecs`).
  - `grader/AGENTS.md` + `grader/CLAUDE.md` (`@AGENTS.md`): published epochs
    stay immutable (`test_epochs.py` / `profiles/LOCK.json`; gate formula fixes
    to a staged epoch and back new scorer logic with randomized ground-truth
    oracles), `BENCH_AV_EPOCH` / `BENCH_VOICE_EPOCH` are import-time process
    globals (multi-epoch tests need separate processes), and Voice
    policy/pilot/calibrator changes must verify on `x86_64-linux` (not
    `aarch64-linux` alone) before merge.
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

## Required

- [Verify and cut over to Voice Epoch 4](/quest/m3/verify-voice-epoch-4.md) - holds `grader/voice-calibrate` edits and Epoch 3 caveat removal until active Voice moves to Epoch 4

## Related

- [Harden A/V adapters, shared Chromium/WAV framing, and Rule 3/8 integrity lints](/quest/m3/harden-av-adapters-and-integrity-lints.md) - owns `adapters/test_integrity_lint.py` Rule 3 `FIELDS` and Rule 8 blind-spot expansion
- [Fix publish macOS portability, Worker range/HEAD gating, and cache-scope blind spots](/quest/m3/fix-publish-macos-worker-and-cache-scopes.md) - sibling `test_cache.py` and `flake.nix` hardening
- [Retire adapters/voice-moq-native into stock moq CLI and drop Cargo from flake.nix](/quest/m4/retire-voice-moq-native-crate.md) - updates its step referencing the deleted `AGENTS.md` Cargo bullet
- [Prune Voice Epoch 3 execution compatibility branches after Epoch 4 cutover](/quest/m3/prune-voice-epoch-3-compat.md) - deletes the Epoch 3 compat code whose temporary caveats are removed from `AGENTS.md`
- [Redesign A/V home page with visual hero, human scorecard, and severity cues](/quest/m3/redesign-av-home-for-humans.md) - implements the updated Rules 6–7 progressive disclosure and visual severity cues on `bench.moq.dev`
