# [M] Neutral offline ASR calibration harness and blind checkpoint comparison

## Goal

Build a reusable, adapter-independent Voice AI calibration and corpus
verification tool (`grader/voice/calibrate.py` and `grader/voice-calibrate`)
that runs the full pinned `voice-epoch-1` corpus through Clean pass-through,
neutral Opus round-trips, repeat determinism checks, full-tail pilot
cancellation checks, and all negative impairment controls, and performs a
strictly blind comparison of pinned offline `sherpa-onnx` Parakeet checkpoints
to gather hard evidence on the `caller-turn-02` `"Van"` → `"Fan"` error without
changing any corpus or model pin unilaterally, leaking references into
recognition, or special-casing prompts.

## Plan

[moq-dev/bench#26](https://github.com/moq-dev/bench/pull/26#issuecomment-7880013838)
and local diagnostic checks on the hash-verified raw `caller-turn-02.wav`
proved that the currently pinned `sherpa-onnx-nemo-parakeet-tdt-0.6b-v2-int8`
checkpoint transcribes `"Van"` as `"Fan"` even with exact pilot cancellation,
`ffmpeg` 16 kHz resampling, `modified_beam_search`, silence padding, DC
removal, and gain scaling. Before deciding whether to update the pinned ASR
checkpoint or re-pin `caller-turn-02`, we need repeatable, blind measurements
across the full pinned corpus and neutral codecs — mirroring `runner/calibrate.py`
for `m0` — with zero unilateral pin changes.

Decided 2026-12-19 (afk, `/quest-afk`):

- ✅ Build the neutral calibration/verification harness and publish blind
  candidate-checkpoint measurements BEFORE any pin change, keeping pin updates
  in a separate maintainer-gated quest
  ([`/quest/m2/voice-grader/oracle-pin-and-corpus-regression.md`](/quest/m2/voice-grader/oracle-pin-and-corpus-regression.md))
  (rejected: changing the Parakeet model pin or corpus asset unilaterally
  during calibration; seeding ASR `hotwords_file` from reference transcripts;
  adding a `"fan"` → `"van"` exception; weakening the 100% Clean entity floor).

Implementation steps:

- **Reusable calibration & full-corpus verification CLI (`grader/voice/calibrate.py`,
  `grader/voice-calibrate`):**
  - Support two deterministic modes sharing the same pinned corpus loader and
    scoring pipeline:
    1. `--verify` (live full-corpus regression against the active pinned model):
       - Runs `grader/voice-stamp` against the pinned `voice-epoch-1` manifest,
         grades all 4 `caller-turn-01..04` prompts and both
         `downlink-reply-01..02` clips on Clean pass-through twice, and asserts
         byte-identical output across all 5 files (`report.json`,
         `transcript.json`, `voice-timeline.jsonl`, `conversation.wav`,
         `comparison.mp4`) plus valid FFmpeg stream decoding.
       - Independently checks full-duration sample-for-sample pilot
         cancellation (including the 60/70/80 ms tails of callers `01/03/04`
         and 90/10 ms tails of replies `01/02`) against the cached raw WAVs.
       - Runs neutral `ffmpeg` `libopus` encode/decode round-trips at 32, 48,
         and 64 kbps (independent of any contender adapter, mirroring
         `runner/calibrate.py`) and reports Clean headroom across all 4 callers
         and both replies.
       - Runs all deterministic negative impairment controls from PR #26
         (entity blackout, mid-utterance IP-rebind drop, downlink TTS stall,
         delayed barge-in stop, uncancelled large-room RIR echo, plus a
         truncated/zeroed-tail anti-fabrication control) and asserts every
         impairment degrades its paired metrics without hiding coverage.
       - Enforces the original Voice AI Clean baseline floors (`WER`, 100%
         high-stakes entity accuracy, `100%` intelligible turns, ViSQOL v3,
         `>=98%` speech/audio coverage, zero silence/underruns). Until
         [`oracle-pin-and-corpus-regression.md`](/quest/m2/voice-grader/oracle-pin-and-corpus-regression.md)
         lands, `--verify` is expected to report the `caller-turn-02` `"Van"` →
         `"Fan"` entity failure under the current `v2-int8` pin; this PR
         records that expected failure rather than gating on it or working
         around it.
    2. `--compare-checkpoints` (blind offline ASR calibration):
       - Evaluates pinned `sherpa-onnx` offline Parakeet checkpoints from
         `k2-fsa/sherpa-onnx` `asr-models` — `parakeet-tdt-0.6b-v2-int8`
         (current 460 MiB pin), `parakeet-tdt-0.6b-v3-int8` (465 MiB), and
         `parakeet-tdt-0.6b-v2-fp16` (1069 MiB) — each pinned by explicit URL
         and SHA-256 in the calibration script only (leaving
         `grader/voice/model.py` untouched).
       - Runs every checkpoint strictly blind (single-thread deterministic
         greedy decoding, identical 16 kHz resampling, zero `hotwords_file`,
         zero reference text passed into recognition, zero prompt special
         cases) on: raw unstamped `caller-turn-01..04`, pilot-cancelled Clean
         pass-through, neutral Opus 32/48/64 kbps, and negative entity/name
         corruption controls (confirming genuinely wrong names/numbers still
         fail).
       - Emits a structured JSON and plain-text summary table with per-prompt
         WER, entity accuracy, `"Van"` vs `"Fan"` transcription, repeat-run
         determinism, wall time, and peak RSS.
- **Offline unit & anti-leakage tests (`grader/test_voice.py`, `quest.toml` `pr`
  tier):**
  - Test the calibration runner's report schema, determinism diff failure
    detection, negative-control assertion failures, neutral-codec command
    construction, and anti-leakage invariants (mocking `sherpa_onnx` to assert
    neither `hotwords_file` nor reference text/entities are ever supplied to
    the recognizer).
- **Run and report calibration evidence in this PR:**
  - Execute `quest gate grader/voice-calibrate --compare-checkpoints` directly
    (not via `quest test`) and include the full empirical comparison table and
    observed `--verify` output in the PR's `## Validation` section so the
    maintainer can immediately decide
    [`oracle-pin-and-corpus-regression.md`](/quest/m2/voice-grader/oracle-pin-and-corpus-regression.md)
    without guesswork. Do not modify `grader/voice/model.py`, `grader/stamp.py`,
    or `quest.toml` in this quest.

## Required

- [Versioned spoken-form text normalization for Voice AI grading](/quest/m2/voice-grader/text-normalization.md) - calibration measurements must use the versioned spoken-form normalizer rather than raw orthographic token matching
- [Align and pilot-cancel incomplete final 100 ms blocks without fabricating coverage](/quest/m2/voice-grader/tail-pilot-cancellation.md) - calibration and Clean verification must run on fully pilot-cancelled prompts including 60/70/80 ms tails

## Related

- [moq-dev/bench#8](https://github.com/moq-dev/bench/issues/8) - parent Voice AI corpus and grader issue
- [Adopt calibrated ASR oracle pin and enable live full-corpus regression](/quest/m2/voice-grader/oracle-pin-and-corpus-regression.md) - consumes this quest's calibration CLI and empirical checkpoint report
- [Verify all Voice AI graders end-to-end against pinned corpus](/quest/m2/voice-grader/README.md) - waits on this epic child before rerunning full corpus verification
