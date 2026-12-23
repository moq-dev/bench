# [S] Replace caller-turn-02 with calibrated prompt and enable live full-corpus regression

## Goal

Replace the acoustically borderline `caller-turn-02` prompt (`"Van"` → `"Fan"`
across all three Parakeet checkpoints) on `corpus.moq.dev` using a
pre-registered deterministic selection filter, record `corpus_manifest_sha256`
provenance alongside a `SCHEMA_VERSION` bump so historical scores never mix,
and wire `grader/voice-calibrate --verify` as a repeatable live full-corpus
regression target across all four pinned human prompts, both downlink replies,
neutral 24 kHz PCM16 and Opus 32/48/64 kbps (AUDIO and VOIP) round-trips,
repeat determinism, tail pilot cancellation, and negative impairment controls.

## Plan

Blind calibration in [moq-dev/bench#45](https://github.com/moq-dev/bench/pull/45)
proved that `v2-int8`, `v3-int8`, and `v2-fp16` all hear `"Fan"` on raw, Clean,
and Opus 48/64 kbps audio for speaker 237's `caller-turn-02.wav` (flipping to
`"Van"` only at Opus 32 kbps), while `v3-int8` also regresses `"Paul's"` →
`"Pauls"` on `caller-turn-04`.

Decided 2026-12-19 (afk, `/quest-afk`, unsure — recorded for `/quest-back`):

- ✅ Wire the repeatable live full-corpus regression (`grader/voice-calibrate
  --verify`) into `quest.toml` under `tier = "nightly"` scoped to
  `paths = ["grader/voice/**", "grader/audio.py", "grader/stamp.py"]` plus a
  one-command `just voice-verify` (`quest test --only voice-corpus-live`)
  recipe so unrelated `m0`/adapter pushes do not force a cold model download in
  `.githooks/pre-push` (`just ci`).

Decided 2026-12-23 (maintainer, `/quest-run`, following `/quest-advice`):

- ✅ Keep `parakeet-tdt-0.6b-v2-int8` as the single pinned offline transducer
  oracle and replace `caller-turn-02` at new immutable R2 URLs on
  `corpus.moq.dev` (retaining all original R2 objects untouched so historical
  checkouts never fail SHA-256 checks) using a **pre-registered deterministic
  catalog-order filter**: single real `LibriTTS test-clean` speaker, proper
  name(s) plus self-correction/discourse turn, comparable duration and entity
  density to the original `caller-turn-02`, selecting the first candidate in
  sorted catalog order that passes blind 0% WER / 100% entity accuracy across
  raw, Clean, 24 kHz PCM16, and Opus 32/48/64 kbps (AUDIO + VOIP) on **both**
  `parakeet-tdt-0.6b-v2-int8` and `parakeet-tdt-0.6b-v2-fp16` (rejected:
  searching non-Parakeet checkpoints like `canary-180m-flash` that break
  frame-synchronous transducer timestamps and leave speaker 237's `/v/`-`/f/`
  boundary as a codec lottery; relaxing Clean floors or special-casing `"Van"`).
- ✅ Record `corpus_manifest_sha256` alongside `text_normalizer_version` and
  `asr_model_sha256` in `report.json` and `transcript.json`, and increment
  Voice `SCHEMA_VERSION` by 1 from `main` (updating
  `profiles/voice-epoch-1/policy.toml` and keeping all prior versions in
  `SUPPORTED_SCHEMA_VERSIONS`, `EPOCH = 1`) so pre- and post-replacement scores
  can never mix. Batch `word_timestamps_ms` into the re-pinned manifest if
  available from forced alignment / transducer timestamps to advance
  [moq-dev/bench#48](https://github.com/moq-dev/bench/issues/48).

Implementation steps:

- **Pre-registered deterministic candidate selection & blind verification:**
  - Document the exact deterministic `LibriTTS test-clean` filter criteria
    before running ASR and take the first candidate in sorted catalog order
    that passes blind 0% WER / 100% entities across raw, Clean, 24 kHz PCM16,
    and Opus 32/48/64 kbps (AUDIO and VOIP) on both `v2-int8` and `v2-fp16`.
  - Update `CORRUPTIONS` in `grader/voice/calibrate.py` to target the
    replacement `caller-turn-02` proper name's exact sample spans (retiring the
    `"Van"`/`"Fan"`-specific helper) and confirm the active `v2-int8` oracle
    rejects every corruption control with 0% accuracy on the damaged entity.
- **Immutable R2 publication & provenance (`grader/stamp.py`, `grader/voice/score.py`, `grader/voice/report.py`, `profiles/voice-epoch-1/policy.toml`):**
  - Upload the replacement `caller-turn-02` WAV and updated manifest at new
    immutable R2 URLs on `corpus.moq.dev` (leaving original URLs intact), and
    update `VOICE_MANIFEST` and `VOICE_ASSETS` URLs and SHA-256 pins in
    `grader/stamp.py`.
  - Add `corpus_manifest_sha256` to `report.json` and `transcript.json`, and
    increment Voice `SCHEMA_VERSION` by 1 from `main` (updating
    `SUPPORTED_SCHEMA_VERSIONS` and `profiles/voice-epoch-1/policy.toml`).
- **Enable repeatable live full-corpus regression (`quest.toml`, `justfile`):**
  - Add `[tests.voice-corpus-live]` in `quest.toml` (`tier = "nightly"`,
    `paths = ["grader/voice/**", "grader/audio.py", "grader/stamp.py"]`)
    running `grader/voice-calibrate --verify` against the pinned corpus and
    active pinned model, plus a `just voice-verify` recipe invoking
    `quest test --only voice-corpus-live`.
- **Verification:**
  - Run `just check`, `just ci`, and `just voice-verify` locally through
    `quest gate`, confirming all 4 pinned callers and both replies pass all
    Clean floors (0% WER, 100% high-stakes entities, 100% intelligible turns,
    ViSQOL v3, `>=98%` speech coverage, exact tail pilot cancellation,
    byte-identical repeat runs, neutral 24 kHz PCM16 + Opus 32/48/64 kbps
    AUDIO/VOIP headroom, and all negative impairment/PLC controls).

## Required

- [Fix Voice AI grader fairness for Opus VOIP, WSOLA, AEC pre-speech echo, and 24 kHz downlink ViSQOL](/quest/m2/voice-grader/fair-voice-grader.md) - finalizes the Voice grader formulas and `calibrate.py` Opus VOIP / 24 kHz PCM16 / WSOLA / PLC controls used to select and verify the replacement `caller-turn-02`

## Related

- [moq-dev/bench#8](https://github.com/moq-dev/bench/issues/8) - parent Voice AI corpus and grader issue
- [moq-dev/bench#48](https://github.com/moq-dev/bench/issues/48) - `rebind_wer` benefits from `word_timestamps_ms` in the re-pinned manifest
- [Verify all Voice AI graders end-to-end against pinned corpus](/quest/m2/voice-grader/README.md) - waits on this epic child before rerunning full corpus verification
