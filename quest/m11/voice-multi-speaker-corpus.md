# [M] Expand Voice corpus to deterministic multi-speaker and multi-accent set

## Goal

Scaffold staged Voice Epoch 6 (`profiles/voice-epoch-6/`, `staged = 6` in
`profiles/voice/epochs.toml`) and graduate the Voice AI benchmark beyond a
single English speaker (`caller-turn-01`, the active baseline in
`profiles/voice-epoch-4/policy.toml:33`) (`VISION.md` North-Star Bet #4) by
curating, pinning, and cross-architecture calibrating a deterministic
multi-speaker, multi-accent offline corpus (3 distinct speakers mapped across
seeds 1–3, keeping seed 1 on `caller-turn-01` for cross-epoch continuity) that
passes `grader/voice-calibrate --verify` cleanly on both `x86_64-linux` and
`aarch64-linux` without exploding Voice sweep runtime.

## Plan

Decided 2027-01-01 (maintainer, `/quest-plan` vision backlog audit; refined
after round-1 review):

- ✅ Assign 3 distinct speakers deterministically across seeds 1–3 (keeping
  seed 1 on `caller-turn-01` for direct cross-epoch comparison and mapping
  seeds 2 and 3 to two additional accents/vocal registers) rather than
  multiplying every scenario by 3×, avoiding wall-clock matrix explosion while
  documenting explicitly in `publish/voice.json` and `site/` that Epoch 6 seed
  spreads reflect both speaker and timing variation (`AGENTS.md` Rules 5–6).
- ✅ Prevent blackout-anchor mismatches against different clip lengths (e.g.,
  `blackout-500-end` starting at `5500 ms + up to 350 ms` offset): require
  newly selected caller clips to match `caller-turn-01`'s active speech
  duration (`~6.46 s`, verified before selection) **or** support per-clip
  blackout anchors in `profiles/voice-epoch-6/policy.toml`, and extend
  `CALLER_TICKS` in `runner/voice/bundle.py:27` to resolve per-asset duration
  rather than assuming one fixed clip length.

Implementation steps:

- **Scaffold staged Voice Epoch 6 (`profiles/voice-epoch-6/`,
  `profiles/voice/epochs.toml`)**:
  - Copy `profiles/voice-epoch-5/policy.toml` to
    `profiles/voice-epoch-6/policy.toml`, bump `epoch = 6` and
    `schema_version`, and register `staged = 6` in `profiles/voice/epochs.toml`
    while keeping Voice Epochs 1–5 immutable.
- **Curate & pin multi-speaker open-license clips (`grader/stamp.py`,
  `profiles/voice-epoch-6/`)**:
  - Select 2 additional open-license caller/reply speech clips (e.g. LibriTTS /
    VCTK / Common Voice CC0 speakers spanning varied pitch, speaking rate, and
    accents, each with clear high-stakes entities such as dates, amounts, and
    proper nouns, and active speech duration matching `caller-turn-01`'s
    blackout windows) using an explicit pre-recognition filter posted before
    scoring (following `caller-turn-02`'s selection-method precedent in
    `grader/README.md`).
  - Verify that the pinned offline Parakeet recognizer transcribes every
    selected clip with 0% WER across raw, Clean, 24 kHz PCM16, and Opus
    `voip`/`audio` at 32/48/64 kbps on both `x86_64-linux` and `aarch64-linux`.
  - Publish a new immutable corpus manifest version and pin its URL and
    SHA-256 in `grader/stamp.py` and `profiles/voice-epoch-6/policy.toml`
    (do **not** add staged files or external manifest hashes to
    `profiles/LOCK.json` while `active = 5`, since
    `test_epochs.py:test_published_profiles` requires `LOCK.json` keys to equal
    published epoch folders; `profiles/LOCK.json` locks Epoch 6 at cutover).
- **Wire per-seed speaker mapping, duration lookup, & calibration
  (`runner/voice/`, `grader/voice/`)**:
  - Map seeds 1, 2, 3 deterministically to `caller-turn-01` plus the two new
    pinned caller/reply assets in `profiles/voice-epoch-6/policy.toml`
    (recording exact `uplink_asset_id` and `downlink_asset_id` in every seed's
    `metadata.json` and `report.json`), and update `runner/voice/bundle.py:27`
    (`CALLER_TICKS`) and `runner/voice/inputs.py` to support per-seed assets
    and per-asset lengths cleanly.
  - Run `grader/voice-calibrate --verify --epoch 6` across all pinned clips on
    both `x86_64-linux` and `aarch64-linux` verifying `buzz_ms == 0`, Clean
    ViSQOL/WER/entity separation, and 16 kbps / telephone-band rejection.
  - Ensure `site/` per-seed transcript diffs (`Words.astro`) and audio players
    display each seed's exact reference transcript cleanly and document the
    multi-speaker seed design in `publish/voice.json`.
- **Tests**:
  - Update `grader/test_voice.py`, `runner/test_voice.py`,
    `publish/test_publish.py`, and `site/test/voice.test.ts` to cover
    multi-speaker per-seed assets and blackout-window bounds on staged Epoch 6
    while preserving Epochs 1–5 compatibility.
- Run `just check` and `just ci`.

## Required

- [Verify and cut over to Voice Epoch 5](/quest/m6/verify-voice-epoch-5.md) - Voice Epoch 5 cuts over before Epoch 6 is staged

## Hosts

- linux - `grader/voice-calibrate --verify` runs on Linux (`x86_64` and `aarch64` cross-arch check)

## Related

- [Enable MoQ browser Wasm AEC in staged Voice Epoch 6](/quest/m11/voice-moq-browser-wasm-aec.md) - builds on the `profiles/voice-epoch-6/` scaffold created here
- [Add track-swap barge-in (STFU) scenarios in staged Voice Epoch 6](/quest/m11/voice-epoch-6-barge-in-stfu.md) - builds on the `profiles/voice-epoch-6/` scaffold created here
