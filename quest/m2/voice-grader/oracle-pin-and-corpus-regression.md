# [S] Adopt calibrated ASR oracle pin and enable live full-corpus regression

## Goal

Apply the maintainer-approved calibration resolution for the `caller-turn-02`
`"Van"` → `"Fan"` recognition error (recording exact oracle provenance and
bumping `SCHEMA_VERSION` so historical scores never mix) and wire
`grader/voice-calibrate --verify` as a repeatable live full-corpus regression
target across all four pinned human prompts, both downlink replies, neutral
Opus round-trips, repeat determinism, tail pilot cancellation, and negative
impairment controls.

## Plan

Because `parakeet-tdt-0.6b-v2-int8` mishears `"Van"` as `"Fan"` on the raw
hash-verified `caller-turn-02.wav` audio (even after exact pilot cancellation
and neutral preprocessing), resolving Clean without dropping prompts, weakening
the 100% entity floor, leaking references, or special-casing prompts requires
an explicit maintainer decision backed by the blind calibration report in
[moq-dev/bench#45](https://github.com/moq-dev/bench/pull/45). It found that
`v2-int8`, `v3-int8` and `v2-fp16` all hear `"Fan"` on raw, Clean and Opus
48/64 kbps audio, and all hear `"Van"` only at Opus 32 kbps. `v3-int8` also
loses the `"Paul's"` entity in `caller-turn-04` by writing `"Pauls"` at Opus 32
and 64 kbps.

Decided 2026-12-19 (afk, `/quest-afk`, unsure — recorded for `/quest-back`):

- ✅ Wire the repeatable live full-corpus regression (`grader/voice-calibrate
  --verify`) into `quest.toml` under `tier = "nightly"` scoped to
  `paths = ["grader/voice/**", "grader/audio.py", "grader/stamp.py"]` plus a
  one-command `just voice-verify` (`quest test --only voice-corpus-live`)
  recipe so unrelated `m0`/adapter pushes do not force a 460–1069 MiB cold
  model download in `.githooks/pre-push` (`just ci`), while voice-grader PRs
  and verification runs execute the live regression deterministically via
  `just voice-verify` (note: no automated nightly workflow exists in this repo
  yet, so `nightly` currently functions as an opt-in tier invoked by
  `just voice-verify` until a scheduled runner is added; alternatives: put
  `voice-corpus-live` in `tier = "gate"` so every `just ci` runs it from
  `~/.cache/moq-bench`; keep it manual-only outside `quest.toml`).

Implementation steps:

- **Apply the maintainer-selected resolution from `## Waiting`:**
  - If updating the ASR oracle pin in `grader/voice/model.py`: pin the
    approved `sherpa-onnx` archive by exact URL + SHA-256 (same deterministic
    single-thread greedy decoding, zero hotwords or reference leakage), update
    `asr_model_sha256` provenance in `report.json` / `transcript.json`, and
    increment `SCHEMA_VERSION` by 1 from `main` (preserving all prior versions
    in `SUPPORTED_SCHEMA_VERSIONS`, `EPOCH = 1`) per Anti-Tamper Rule 6 so
    scores across oracle pins never mix.
  - If replacing `caller-turn-02` on `corpus.moq.dev` instead: keep existing
    corpus manifest and WAV URLs immutable (retain the old R2 objects so
    earlier checkouts with empty caches never fail their pinned SHA-256
    checks), publish the verified replacement `LibriTTS test-clean`
    proper-name + self-correction prompt and updated manifest at new URLs
    (even for a pre-publication `voice-epoch-1` revision, or a bumped corpus
    version per the maintainer's pick), update both the URLs and SHA-256
    pins in `grader/stamp.py`, and verify all 11 assets live.
- **Enable repeatable live full-corpus regression (`quest.toml`, `justfile`):**
  - Add `[tests.voice-corpus-live]` in `quest.toml` (`tier = "nightly"`,
    `paths = ["grader/voice/**", "grader/audio.py", "grader/stamp.py"]`)
    running `grader/voice-calibrate --verify` against the pinned corpus and
    active pinned model, plus a `just voice-verify` recipe invoking
    `quest test --only voice-corpus-live`.
- **Verification:**
  - Run `just check`, `just ci`, and `just voice-verify` locally through
    `quest gate`, confirming all 4 pinned callers and both replies pass Clean
    floors (0% formatting-induced WER, 100% high-stakes entity accuracy
    across all entities of the active pinned prompts — including `"Van"` if
    the current `caller-turn-02` is kept, or the replacement prompt's
    entities if replaced — 100% intelligible turns, ViSQOL v3, `>=98%`
    speech/audio
    coverage, exact tail pilot cancellation, byte-identical repeat runs,
    neutral Opus 32/48/64 kbps headroom, and all negative impairment controls).

## Waiting

- Maintainer: How should we resolve `caller-turn-02`, now that blind calibration ([moq-dev/bench#45](https://github.com/moq-dev/bench/pull/45)) shows `v2-int8`, `v3-int8` and `v2-fp16` all transcribe its `"Van"` as `"Fan"` on raw, Clean and Opus 48/64 kbps audio?
  - Keep `parakeet-tdt-0.6b-v2-int8` and replace `caller-turn-02` in a re-pinned pre-publication `voice-epoch-1` (or bumped) corpus bundle on `corpus.moq.dev` (Recommended) - no Parakeet checkpoint resolves the name, and `v2-int8` passes every other prompt and codec rate at the lowest cost; swaps in another open `LibriTTS test-clean` proper-name + self-correction utterance verified at 0% WER / 100% entities
  - Evaluate another non-hallucinating offline `sherpa-onnx` checkpoint (such as `canary-180m-flash` or `parakeet-unified`) - keeps all 4 exact pinned audio files while broadening the offline oracle search beyond Parakeet TDT 0.6B, with no evidence yet that one hears `"Van"`

## Related

- [moq-dev/bench#8](https://github.com/moq-dev/bench/issues/8) - parent Voice AI corpus and grader issue
- [Verify all Voice AI graders end-to-end against pinned corpus](/quest/m2/voice-grader/README.md) - waits on this epic child before rerunning full corpus verification
