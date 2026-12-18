# [S] Curate and pin Voice AI human speech and RIR corpus on corpus.moq.dev

## Goal

Curate and publish a compact, deterministic real-human Voice AI audio corpus on
`corpus.moq.dev` (caller prompts with high-stakes digits, order numbers, names,
and semantic pivot phrases; natural downlink reply speech clips; timed barge-in
utterances; and real Room Impulse Responses such as OpenSLR SLR28) and add
SHA-256-pinned fetching and pilot-stamping in `grader/stamp.py` producing a
reproducible `voice-epoch-1` fixture directory (`corpus.json` + 48 kHz mono
PCM16 WAVs + RIR WAVs).

## Plan

Decided 2026-12-18 (maintainer, `/quest-import` on
[moq-dev/bench#8](https://github.com/moq-dev/bench/issues/8)): ✅ host compact
real human speech (caller prompts with high-stakes digits/entities/semantic
pivots + natural downlink reply clips) and real RIRs (e.g., OpenSLR SLR28) on
`corpus.moq.dev` and SHA-256 pin them in `grader/stamp.py` (rejected: synthetic
Piper TTS for caller speech; direct 330 MB–1.3 GB OpenSLR archive downloads).

Implementation steps:

- **Voice AI fixture layout (`corpus.json` + 48 kHz mono PCM16 WAVs):**
  - Pin each asset URL and SHA-256 digest in `grader/stamp.py` using the
    existing `fetch()` verifier (reusing `~/.cache/moq-bench`, failing loud on
    any hash mismatch or truncated WAV).
  - Include:
    - Multi-turn real-human caller prompts containing high-stakes entities
      (digits, order numbers, proper names, and semantic pivot phrases such as
      `"should I walk or drive to the car wash?"`) where losing 200–1500 ms
      changes the meaning, with ground-truth normalized transcripts, entity
      spans, and speech-activity windows in `corpus.json`.
    - Natural downlink speech reply clips (~8 s spoken duration for
      faster-than-real-time TTS burst delivery, e.g., generated in ~1.5 s with
      90 ms TTFB) and timed caller barge-in interruption utterances with exact
      onset offsets.
    - 2–3 license-verified real room impulse responses curated from OpenSLR
      SLR28 (resampled to 48 kHz mono PCM16, keeping the full corpus compact).
- **Stamping CLI (`grader/stamp.py` / `grader/voice-stamp`):**
  - Keep `m0`'s existing `grader/stamp <output>` 720p30 + `CA01_01.wav`
    contract untouched.
  - Add a Voice AI stamping entrypoint (`grader/voice-stamp <output>`) that
    fetches and verifies every pinned asset, mixes the deterministic 6 kchip/s
    pilot tone (calibrated so clean Parakeet WER and ViSQOL v3 remain
    unaffected) into caller/downlink PCM fixtures, and writes `corpus.json`
    plus stamped 48 kHz mono PCM16 WAVs and raw RIR WAVs.
- **Unit & negative tests (`quest.toml` `pr` tier):**
  - Verify SHA-256 mismatch rejection, `corpus.json` schema validation, 48 kHz
    mono PCM16 format enforcement, and deterministic pilot-stamped output
    without hitting the network.

## Waiting

- Maintainer (action): record or license-curate the compact real-human caller prompts (high-stakes digits, order numbers, names, and semantic pivot phrases), natural downlink reply speech clips, timed barge-in utterances, and selected 48 kHz OpenSLR SLR28 RIR WAVs, and upload the immutable `voice-epoch-1/` bundle and `manifest.json` to Cloudflare R2 backing `corpus.moq.dev`. Agents cannot complete this alone because natural human voice recording/selection and authenticated R2 uploads to `corpus.moq.dev` require the maintainer. Check: `curl -sfI https://corpus.moq.dev/voice-epoch-1/manifest.json` returns HTTP 200 and every asset listed in `manifest.json` downloads with its recorded SHA-256 digest.

## Related

- [moq-dev/bench#8](https://github.com/moq-dev/bench/issues/8) - parent Voice AI corpus and grader issue
- [Voice AI uplink ASR, TTS-burst, and IP-rebind grader](/quest/m2/voice-grader/uplink-and-tts.md) - consumes the stamped `corpus.json` fixture directory contract
