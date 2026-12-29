# [S] Prune unpublished voice-epoch-2, unused barge-in scorer code, and retired shims

## Goal

Delete dead compatibility baggage and zero-scenario speculative code paths
while keeping every published epoch (Voice Epochs 1 & 3 and A/V Epoch 1)
strictly readable and immutable (`AGENTS.md` Rule 6): delete unpublished
`profiles/voice-epoch-2/`, remove speculative unused barge-in scorer paths from
`grader/voice/` (retaining only legacy read compatibility for published Epochs
1–3), and prune any `flake.nix` compatibility workarounds already superseded by
the pinned flake inputs.

## Plan

Decided 2026-12-29 (maintainer, `/quest-plan`):

- ✅ Delete unpublished `profiles/voice-epoch-2/` and speculative unused
  barge-in scorer code rather than carrying dead epoch/scorer scaffolding forward
  (rejected: keep unpublished `voice-epoch-2` and zero-scenario schema-2
  barge-in code indefinitely).

Implementation steps:

- **Delete unpublished `profiles/voice-epoch-2/`**:
  - Voice Epoch 2 was cancelled twice before publication (runs `52381624459`
    and `52406811075`) and never published to R2; published `profiles/voice-epoch-1`
    already carries `schema_version = 19` readability in
    `profiles/voice/epochs.toml`.
  - Delete `profiles/voice-epoch-2/policy.toml`, remove `[epochs.2]` from
    `profiles/voice/epochs.toml`, drop epoch `2` from
    `publish/test_publish.py:test_retained_voice_epochs` and drop `2` /
    `retained(2)` from `site/test/data.test.ts:92` and `:129` (deleting any
    leftover `voice-epoch-2` fixture file), and simplify any `published = false`
    workaround added solely for `[epochs.2]` in `test_epochs.py` /
    `profiles/LOCK.json` (also confirming `site/test/data.test.ts:10`'s A/V
    unknown-epoch-2 test stays green and unknown Voice epoch 2 is rejected).
- **Delete speculative unused barge-in scorer code** (preserving immutable
  published Epochs 1 & 3):
  - Zero barge-in scenarios exist in Voice Epochs 1–5 (`quest/m2/README.md`).
    Future `0.23+` track-swap `STFU` barge-in will be built fresh against its
    actual protocol contract once upstream lands it.
  - Delete `_wire_bytes()`, `_barge_in_metrics()`, and all
    `scenario == "barge-in"` branches in `grader/voice/score.py`, the
    `"barge-in/*"` control in `grader/voice/calibrate.py`, the `"barge-in"`
    branch in `publish/voice.py:145`, and barge-in-only unit tests in
    `grader/test_voice.py`.
  - **Preserve published epochs (`AGENTS.md` Rule 6)**:
    - Keep `barge-in-01.wav` and `barge-in-02.wav` in `grader/stamp.py` because
      they are pinned inside the immutable published `voice-epoch-1` corpus
      manifest (`VOICE_MANIFEST`).
    - Keep `aec.false_barge_in_rate_pct` (`grader/voice/rir.py:86`) untouched
      (active AEC metric).
    - Keep the 8 legacy nullable barge-in field declarations in
      `profiles/voice/schema.toml` (`[fields]`, lines 41–48) strictly for
      validating retained published Epoch 1–3 reports (`schema_version <= 20`),
      while stopping emission of placeholder `None` barge-in keys in
      `grader/voice/score.py` for Epoch 4+ (`SCHEMA_VERSION >= 21`).
- **Audit and remove superseded `flake.nix` workarounds**:
  - Check whether the currently pinned `moq` revision in `flake.lock` already
    derives `buildPhase` from `buildFeatures` (past `moq#14524`); if so, delete
    the `old.buildPhase` string-replace hack in `flake.nix:78-87`.
  - Check whether `quest/nixpkgs` already provides `playwright-driver >= 1.66.1`;
    if so, delete the `nixpkgs-playwright` input and `playwrightOverlay` in
    `flake.nix:22-46` and update `flake.lock`. (If either pin is not yet newer,
    leave that block untouched rather than sneaking an unrequested flake bump
    into this prune quest.)
- **Validation**:
  - Verify retained published Voice Epochs 1 & 3 fixtures
    (`publish/test_publish.py`, `site/test/data.test.ts`),
    `grader/voice-calibrate --verify` (active & `--epoch 4`), `just check`, and
    `just ci`.

## Required

- [Fix Voice registry validation, static report layout, synthetic blobs, and doc drift](/quest/m3/harden-voice-registry-and-reports.md) - settles `publish/fixtures/` replacement cleanly first
- [Make Voice grading fail-closed, stamp A/V atomically, and lock published epochs](/quest/m3/fail-closed-grader-and-epoch-locks.md) - settles `grader/voice/score.py` and `profiles/LOCK.json` cleanly first

## Hosts

- linux - Voice grader, calibration, publish, and site test suites run on Linux

## Related

- [Verify and cut over to Voice Epoch 4](/quest/m3/verify-voice-epoch-4.md) - Epoch 4 (`schema_version = 21`) omits placeholder `None` barge-in keys
- [Bump moq flake pin for Epoch 2 bounded auto delay](/quest/m4/bump-moq-pin-for-epoch-2.md) - advances `moq` past `#14524` if still needed
