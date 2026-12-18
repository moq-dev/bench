# [L] Voice AI uplink ASR, TTS-burst, and IP-rebind grader

## Goal

Add `sherpa-onnx` and `python3Packages.sherpa-onnx` with a SHA-256-pinned
NVIDIA Parakeet TDT 0.6B v2 model in Nix/grader, define the `voice-epoch-1`
report and timeline schema, and implement the black-box Voice AI grader
(`grader/voice/`) scoring uplink WER, high-stakes entity accuracy,
intelligible-turn %, and end-of-turn latency paired with pilot-aligned
speech-frame coverage, downlink faster-than-real-time TTS-burst TTFA/underruns/
silence %/ViSQOL v3 (reusing `grader/audio.py`), IP-rebind word loss, and
playable side-by-side conversation WAV/MP4 + synced transcript/timeline evidence.

## Plan

Decided 2026-12-18 (maintainer, `/quest-import` on
[moq-dev/bench#8](https://github.com/moq-dev/bench/issues/8)):

- ✅ Raw paired metrics (`wer`, `entity_accuracy_pct`,
  `intelligible_turn_pct`, `end_of_turn_ms`) + orchestrator-boundary wire-byte
  attribution (rejected: opaque `Effective Human Latency` composite formula;
  audio-only wire-byte measurement; defer/close).
- ✅ Offline ASR oracle: NVIDIA Parakeet TDT 0.6B v2 via `sherpa-onnx` (already
  present in pinned `nixpkgs` across `x86_64-linux`, `aarch64-linux`, and
  `aarch64-darwin`) paired with pilot-aligned speech-frame coverage (rejected:
  `whisper.cpp`; dual oracle) — avoids Whisper's silence hallucinations and LM
  gap-filling during blackouts, emits direct token timestamps, beats Whisper
  Large-v3 on short-form English WER, and runs ~4–5x faster on CPU.

Implementation steps:

- **Nix & pinned Parakeet model (`flake.nix`, `grader/voice/`):**
  - Add `pkgs.sherpa-onnx` and `ps.sherpa-onnx` to `devShells.default` in
    `flake.nix` (keeping `nixpkgs.follows = "quest/nixpkgs"`).
  - Pin the exact NVIDIA Parakeet TDT 0.6B v2 `sherpa-onnx` checkpoint archive
    by URL + SHA-256 in `grader/voice/` (cached under `~/.cache/moq-bench`,
    verified before load, zero API keys, deterministic greedy decoding with
    fixed thread settings).
- **`voice-epoch-1` schema (`schema_version: 1`, `suite: "voice"`, `epoch: 1`):**
  - Match `grader/report.py`'s integer `epoch` convention (`epoch: 1` for
    `voice-epoch-1`, `2` for `voice-epoch-2`, `3` for `voice-epoch-3`) paired
    with `suite: "voice"`.
  - Define atomic output directory emission (`report.json`, `transcript.json`,
    `voice-timeline.jsonl`, `conversation.wav`, `comparison.mp4`) following
    `grader/grade.py`'s temp-directory rename pattern.
  - Pair every conditional score (`wer`, `entity_accuracy_pct`, `visqol_mos`)
    with its coverage and interruption metrics (`speech_coverage_pct`,
    `audio_coverage_pct`, `silence_pct`, `underruns`).
  - Keep wire-byte attribution (`post_interrupt_wire_bytes`) at the
    orchestrator boundary: `grader/voice/` reads the orchestrator's cumulative
    byte-counter time series (`wire_bytes_series.jsonl`) when present and
    leaves the field `null` on non-barge-in scenarios.
- **Uplink prompt integrity & IP-rebind word-loss scorer:**
  - Reuse `grader/audio.py`'s `locate()` pilot cross-correlation on 48 kHz mono
    PCM captures to align received speech intervals and compute
    `speech_coverage_pct` over active reference speech windows so ASR
    inference can never hide missing audio.
  - Subtract/cancel the known aligned pilot if needed before resampling to
    16 kHz for `sherpa-onnx` Parakeet TDT 0.6B v2 offline transcription so
    clean pass-through WER stays unperturbed.
  - Score normalized `wer`, exact `entity_accuracy_pct` over `corpus.json`
    high-stakes entities (numbers/dates, proper names, and semantic pivots),
    `intelligible_turn_pct` (turns meeting both WER and 100% high-stakes entity
    accuracy), and `end_of_turn_ms` (last spoken reference word to final
    aligned captured speech/token arrival on the monotonic clock).
  - When run metadata supplies mid-utterance IP-rebind timestamps, compute
    `rebind_words_lost` and `rebind_wer` over the transition window alongside
    full-utterance scores.
- **Downlink faster-than-real-time TTS-burst scorer:**
  - Reuse `grader/audio.py` (`measure()`) for 48 kHz pilot-aligned latency
    percentiles, ViSQOL v3 MOS, `audio_coverage_pct`, `silence_pct`, and
    `underruns`, and compute `ttfa_ms` (burst origin to first aligned active
    speech sample).
- **Playable conversation evidence renderer:**
  - Render `conversation.wav` (A/B reference vs received) and `comparison.mp4`
    (live waveform/timeline, synced reference vs Parakeet hypothesis transcript
    highlighting missed/corrupted entities, and latency/coverage HUD via
    `ffmpeg` + `GRADER_FONT`), plus `voice-timeline.jsonl` and
    `transcript.json`.
- **Golden & negative tests (`quest.toml` `pr` tier):**
  - Run offline deterministic tests (without waiting on `corpus.moq.dev` R2
    uploads, consuming the `corpus.json` fixture directory contract) proving
    clean speech passes WER/entity/ViSQOL floors, a 500 ms blackout over a
    high-stakes entity drops `speech_coverage_pct` and `entity_accuracy_pct`,
    an IP-rebind dropout increments `rebind_words_lost`, a TTS stall increments
    `underruns`/`silence_pct`, and bad timestamps fail loud.

## Related

- [moq-dev/bench#8](https://github.com/moq-dev/bench/issues/8) - parent Voice AI corpus and grader issue
- [Curate and pin Voice AI human speech and RIR corpus on corpus.moq.dev](/quest/m2/voice-grader/corpus.md) - supplies the pinned real-human `corpus.json` fixture bundle
