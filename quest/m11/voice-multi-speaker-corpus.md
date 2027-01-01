# [M] Expand Voice corpus to deterministic multi-speaker and multi-accent set

## Goal

Graduate the Voice AI benchmark beyond a single English speaker
(`caller-turn-02`) in staged Voice Epoch 6 (`profiles/voice-epoch-6/`)
(`VISION.md` North-Star Bet #4) by curating, pinning, and cross-architecture
calibrating a deterministic multi-speaker, multi-accent offline corpus (3–4
distinct speakers with varied vocal registers and high-stakes numeric/proper-
noun entities) that passes `grader/voice-calibrate --verify` cleanly on both
`x86_64-linux` and `aarch64-linux` without exploding Voice sweep runtime.

## Plan

Decided 2027-01-01 (maintainer, `/quest-plan` vision backlog audit):

- ✅ Assign distinct speakers deterministically across the existing 3 seeds
  (or map 3–4 pinned clips cleanly across seeds 1–3 rather than multiplying
  every scenario by 4×), directly testing multi-speaker robustness on every
  cell with zero wall-clock matrix explosion while keeping per-seed determinism
  and `corpus_manifest_sha256` immutability intact (`AGENTS.md` Rules 5–6).

Implementation steps:

- **Curate & pin multi-speaker open-license clips (`grader/stamp.py`,
  `profiles/voice-epoch-6/`)**:
  - Select 3–4 open-license speech clips (e.g. LibriTTS / VCTK / Common Voice
    CC0 speakers spanning varied pitch, speaking rate, and accents, each with
    clear high-stakes entities such as dates, amounts, and proper nouns) using
    an explicit pre-recognition filter posted before scoring (matching
    `caller-turn-02`'s integrity discipline in `grader/README.md`).
  - Verify that the pinned offline Parakeet recognizer transcribes every
    selected clip with 0% WER across raw, Clean, 24 kHz PCM16, and Opus
    `voip`/`audio` at 32/48/64 kbps on both `x86_64-linux` and `aarch64-linux`.
  - Publish a new immutable corpus manifest version and pin its URL and
    SHA-256 in `grader/stamp.py` and `profiles/LOCK.json` (never mutating
    published Epochs 1–5 manifests).
- **Wire per-seed speaker mapping & calibration (`runner/voice/`,
  `grader/voice/`)**:
  - Map seeds 1, 2, 3 deterministically to distinct pinned caller/reply assets
    in `profiles/voice-epoch-6/policy.toml` (recording exact `uplink_asset_id`
    and `downlink_asset_id` in every seed's `metadata.json` and `report.json`).
  - Run `grader/voice-calibrate --verify --epoch 6` across all new clips on
    both `x86_64-linux` and `aarch64-linux` verifying `buzz_ms == 0`, Clean
    ViSQOL/WER/entity separation, and 16 kbps / telephone-band rejection.
  - Ensure `site/` per-seed transcript diffs (`Words.astro`) and audio players
    display each seed's exact reference transcript cleanly.
- **Tests**:
  - Update `grader/test_voice.py`, `runner/test_voice.py`, `publish/test_publish.py`,
    and `site/test/voice.test.ts` to cover multi-speaker per-seed assets on
    staged Epoch 6 while preserving Epochs 1–5 compatibility.
- Run `just check` and `just ci`.

## Required

- [Verify and cut over to Voice Epoch 5](/quest/m6/verify-voice-epoch-5.md) - Voice Epoch 5 cuts over before Epoch 6 is staged

## Hosts

- linux - `grader/voice-calibrate --verify` runs on Linux (`x86_64` and `aarch64` cross-arch check)

## Related

- [Enable MoQ browser Wasm AEC in staged Voice Epoch 6](/quest/m11/voice-moq-browser-wasm-aec.md) - sibling staged Voice Epoch 6 upgrade
- [Add track-swap barge-in (STFU) scenarios in staged Voice Epoch 6](/quest/m11/voice-epoch-6-barge-in-stfu.md) - sibling staged Voice Epoch 6 upgrade
