# [S] Curate and pin Voice AI human speech and RIR corpus on corpus.moq.dev

## Goal

Curate and publish a compact, deterministic real-human Voice AI audio corpus on
`corpus.moq.dev` (caller prompts with high-stakes numbers/dates, proper names,
and semantic pivot phrases; natural downlink reply speech clips; timed barge-in
utterances; and real Room Impulse Responses such as OpenSLR SLR28) and add
SHA-256-pinned fetching and pilot-stamping in `grader/stamp.py` producing a
reproducible `voice-epoch-1` fixture directory (`corpus.json` + 48 kHz mono
PCM16 WAVs + RIR WAVs).

## Plan

Decided 2026-12-18 (maintainer, `/quest-import` on
[moq-dev/bench#8](https://github.com/moq-dev/bench/issues/8)): ✅ host compact
real human speech (caller prompts with high-stakes numbers/dates, proper names,
and semantic pivots + natural downlink reply clips) and real RIRs (e.g., OpenSLR
SLR28) on `corpus.moq.dev` and SHA-256 pin them in `grader/stamp.py` (rejected:
synthetic Piper TTS for caller speech; direct 330 MB–1.3 GB OpenSLR archive
downloads).

Decided 2026-12-18 (maintainer, `/quest-run`, recorded in
[moq-dev/bench#13](https://github.com/moq-dev/bench/pull/13#issuecomment-7850979207)):
✅ agent curated open-licensed real-human speech from OpenSLR SLR60 (`LibriTTS
test-clean`, CC-BY-4.0) and direct-peak-aligned real Room Impulse Responses from
OpenSLR SLR28 (`REVERB 2014`, Apache-2.0) and uploaded the verified 11-asset
`voice-epoch-1/` bundle to `https://corpus.moq.dev/voice-epoch-1/manifest.json`
(SHA-256 `772116a0cb4c32f3ae9dcaf164f9d9eda8a9aea005aa3ecfa1b3f9daac2f2d8a`,
4.6 MiB total; rejected: waiting for manual maintainer recording/upload). Note:
`corpus.moq.dev` returns HTTP 403 to Python's default `Python-urllib`
`User-Agent`, so `grader/stamp.py`'s `fetch()` sends an explicit `User-Agent`
header (e.g. `moq-bench/1`) when fetching pinned assets.

Implementation steps:

- **Voice AI fixture layout (`corpus.json` + 48 kHz mono PCM16 WAVs):**
  - Pin `https://corpus.moq.dev/voice-epoch-1/manifest.json` and each of its 11
    asset URLs and SHA-256 digests in `grader/stamp.py` using the existing
    `fetch()` verifier (reusing `~/.cache/moq-bench`, sending an explicit
    `User-Agent` header, and failing loud on any hash mismatch or truncated
    WAV).
  - Assets already published in `voice-epoch-1/manifest.json`:
    - 4 multi-turn real-human caller prompts (`caller-turn-01`..`04.wav`)
      containing high-stakes numbers/dates, proper names, and self-correction
      semantic pivots (e.g., `caller-turn-01`: `"august fifteenth eighteen
      eighty two ... three weeks before the pearl street station"`,
      `caller-turn-02`: `"percy ... van ... wouldn't come back in three, no,
      six weeks"`, `caller-turn-03`: `"thirty six hours, until the fourth of
      february"`, `caller-turn-04`: `"saint paul's in fifteen nineteen and again
      in fifteen twenty three"`), with ground-truth transcripts, entity lists,
      and speech-activity windows.
    - 2 natural ~8 s downlink speech reply clips (`downlink-reply-01`..`02.wav`)
      for faster-than-real-time TTS burst delivery and 2 timed caller barge-in
      utterances (`barge-in-01`..`02.wav`, `onset_ms: 1500`) from distinct
      speakers.
    - 3 measured real room impulse responses from OpenSLR SLR28
      (`rir-small-room.wav`, `rir-medium-room.wav`, `rir-large-room.wav`,
      48 kHz mono PCM16, direct peak aligned to 0.5 ms).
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

## Related

- [moq-dev/bench#8](https://github.com/moq-dev/bench/issues/8) - parent Voice AI corpus and grader issue
- [Voice AI uplink ASR, TTS-burst, and IP-rebind grader](/quest/m2/voice-grader/uplink-and-tts.md) - consumes the stamped `corpus.json` fixture directory contract
