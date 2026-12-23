# [L] Fix Voice AI grader fairness for Opus VOIP, WSOLA, AEC pre-speech echo, and 24 kHz downlink ViSQOL

## Goal

Fix the three pre-publication Voice AI grader measurement defects uncovered by
the live Voice AI contender adapters ([moq-dev/bench#51](https://github.com/moq-dev/bench/pull/51),
[moq-dev/bench#52](https://github.com/moq-dev/bench/pull/52),
[moq-dev/bench#53](https://github.com/moq-dev/bench/pull/53),
[moq-dev/bench#54](https://github.com/moq-dev/bench/pull/54)) uniformly across
all contenders in a single pre-publication `SCHEMA_VERSION` bump (5 → 6 at
`epoch = 1`) while keeping `m0` A/V conferencing scores untouched and all Clean
and anti-tamper gates strict and row-blind:

1. **Opus VOIP & WSOLA time-scaling alignment ([moq-dev/bench#57](https://github.com/moq-dev/bench/issues/57)):**
   stop falsely counting valid lossless Opus `voip` speech (88% on
   `caller-turn-01` at 0% WER) and legitimate NetEq WSOLA time-scaling as lost
   speech, without crediting real Opus PLC or comfort noise.
2. **Causal AEC pre-speech echo + anti-tamper guards ([moq-dev/bench#58](https://github.com/moq-dev/bench/issues/58)):**
   project pre-speech rendered far-end audio before `synthesize_echo()`, enforce
   uplink capture-span coverage so early truncation cannot fabricate ERLE, and
   lock `far_lead_ms = 1000` in policy.
3. **Uniform 24 kHz / speech-band downlink ViSQOL ([moq-dev/bench#53](https://github.com/moq-dev/bench/pull/53)):**
   eliminate the grader artifact that ranks lossless 384 kbps 24 kHz PCM16
   (`ws-pcm16`, 2.68 MOS) below lossy 32 kbps Opus (`ws-opus`, 3.22 MOS) because
   of the uncancelled 6 kchip/s rectangular-wave pilot and 48 kHz music-mode
   ViSQOL.

## Plan

Decided 2026-12-23 (maintainer, `/quest-run`, following `/quest-advice`):

- ✅ Fix the Voice grader for Opus VOIP and NetEq WSOLA time-scaling in
  `grader/audio.py`, `grader/voice/score.py`, and `runner/voice/bundle.py`,
  keeping `caller-turn-01` and all existing blackout timings unchanged
  (rejected: swapping Clean to `caller-turn-03` with or without a 2 s silent
  settle, which leaves a permanent handicap against WebRTC/Opus-VOIP/WSOLA on
  impaired runs and pressures non-Chrome rows off VOIP mode; splitting Pion out
  first).
- ✅ Apply the causal pre-speech echo fix for
  [moq-dev/bench#58](https://github.com/moq-dev/bench/issues/58) together with
  two anti-tamper/fairness guards in the same `SCHEMA_VERSION` bump: require
  uplink `audio.wav` (`details["clock"]`) to span all scored `far | near` ticks
  so early truncation cannot inflate ERLE with zero-padded silence, and lock
  `far_lead_ms = 1000` (`±100 ms` tolerance) in
  `profiles/voice-epoch-1/policy.toml` and
  `profiles/voice-epoch-1/baseline/aec.toml` (rejected: bare #58 without span
  or lead-in guards; blocking #58 on corpus `word_timestamps_ms`).
- ✅ Keep `ws-pcm16` at 24 kHz mono PCM16 (384 kbps, matching OpenAI Realtime)
  and fix the Voice downlink perceptual scorer uniformly across all rows with a
  single row-blind Clean ViSQOL floor — prefer Google ViSQOL v3 16 kHz speech
  mode (`--use_speech_mode`) in `grader/visqol.nix`, or if TFLite packaging
  across Nix targets is prohibitive AND the offline diagnostic confirms
  `downlink-reply-01/02` have negligible `>12 kHz` speech energy, replace the
  rectangular `.repeat(8)` Voice pilot with a deterministic `<8 kHz`
  band-limited pilot while keeping the unmodified 48 kHz ViSQOL binary
  (rejected: per-row 2.4 Clean floor for `ws-pcm16`; switching `ws-pcm16` to
  48 kHz / 768 kbps; dropping `ws-pcm16`; naively low-passing ref/deg inside
  the 48 kHz audio SVR model).

Implementation steps:

- **Offline calibration diagnostic & expanded controls (`grader/voice/calibrate.py`):**
  - First run an offline diagnostic on cached `downlink-reply-01/02.wav` (and
    `caller-turn-01..04.wav`) comparing FFmpeg `soxr` 48→24→48 kHz ViSQOL MOS on
    unstamped vs pilot-stamped audio to measure how much of the 2.44–2.71 drop
    comes from the 6 kchip/s square-wave pilot vs genuine `>12 kHz` speech
    energy.
  - Extend `grader/voice/calibrate.py` with:
    - Blind positive controls: `ffmpeg -c:a libopus -application voip` at
      24/32/48 kbps across all 4 callers and both replies, neutral FFmpeg
      `soxr` 24 kHz mono PCM16 round-trip, and synthetic 5–10% WSOLA
      time-compression/expansion.
    - Strict negative controls: real `libopus` `opus_decode(NULL)` PLC over
      20/40/100/500 ms losses, sample-repeat PLC, matched-RMS comfort noise,
      zeroed/truncated spans, and a realistic `acoustic_delay_ms = 80`
      pre-speech render AEC control.
- **Opus VOIP & WSOLA alignment fix (`grader/audio.py`, `grader/voice/score.py`, `runner/voice/bundle.py`):**
  - Update Voice alignment/coverage so Opus `voip` (SILK/Hybrid) phase
    dispersion on unvoiced speech and legitimate NetEq WSOLA time-scaling are
    not counted as lost speech:
    - Remove `>8 kHz` / Hybrid-crossover phase sensitivity for voiced steps and
      score genuinely unvoiced reference frames via aligned short-time
      spectral-envelope fidelity strictly conditioned on the unstamped
      reference, verified to reject real Opus PLC and comfort noise on every
      negative control.
    - Replace the rigid `±24`-sample shift expansion and strictly
      non-overlapping 480-sample DP constraint in `locate()` with monotonic
      WSOLA-tolerant tracking (strictly advancing capture positions without
      allowing duplicate/PLC matches to reuse the same capture span). Update
      `_cancel_matches` (`grader/voice/score.py`) so each captured sample has
      the pilot subtracted at most once when adjacent WSOLA matches overlap
      (never double-subtracting the `±400` pilot), and update `audio.measure()`
      (`grader/audio.py`) to join only the non-overlapping slice of each match
      so ViSQOL never scores repeated fragments.
  - Have Voice count silence only where the unstamped reference is active for
    both uplink and downlink (updating `audio.interruptions` in
    `grader/audio.py`, `grader/voice/score.py`, `calibrate.floor_failures` in
    `grader/voice/calibrate.py`, and `runner/voice/bundle.py:clean()` against
    `AGENTS.md` Rule 4) so stock Opus DTX/VAD during silent pauses is not
    falsely penalized while keeping `speech_coverage_pct >= 98` and
    `silence_pct <= 2` strict.
  - Keep `m0` A/V conferencing `grader.test_golden` scores untouched (if shared
    `grader/audio.py` logic changes `m0`, isolate Voice-only helpers so `m0`
    stays bit-identical).
- **Causal AEC pre-speech echo & anti-tamper guards (`grader/voice/score.py`, `profiles/voice-epoch-1/`, `runner/voice/`, `adapters/voice-moq-js/`):**
  - In `grader/voice/score.py` (`grade()`), when `len(speaker_clock) and
    speaker_clock[0] < 0`, compute `pre = max(0, math.ceil(-speaker_clock[0] *
    48 / audio.STEP) * audio.STEP)`, project `clean` onto `[-pre, count)`, run
    `synthesize_echo()` on the full render so causal delay/RIR tails and
    full-clip ENR calibration match physics, and slice `echo = full_echo[pre :
    pre + count]`.
  - Add the uplink capture-span guard before `score_aec()`: require
    `len(details["clock"]) > 0` and `details["clock"][0] <= first_active_ms`
    and `details["clock"][-1] >= last_active_ms` (bounding `far | near` ticks)
    so truncated or late-starting `audio.wav` captures fail loud.
  - Lock `far_lead_ms = 1000` in `profiles/voice-epoch-1/policy.toml` and
    `profiles/voice-epoch-1/baseline/aec.toml`, propagate/validate it in
    `runner/voice/matrix.py` and `runner/voice/run.py`, verify in
    `grader/voice/score.py` (when present in metadata) that the first active
    rendered tick in `speaker_clock` falls within `±100 ms` of `-far_lead_ms`,
    and update already-landed `adapters/voice-moq-js/` to read `far_lead_ms`
    from policy (replacing its hardcoded 800 ms interrupt offset) so its tests
    stay green.
- **Uniform Voice downlink perceptual scorer (`grader/visqol.nix` or `grader/stamp.py` + `grader/voice/score.py`):**
  - Implement the chosen path from the diagnostic above (official ViSQOL v3
    16 kHz `--use_speech_mode` verified against Google's speech conformance
    vector, or deterministic `<8 kHz` band-limited Voice pilot if TFLite
    packaging across Linux/macOS is prohibitive and `>12 kHz` downlink speech
    energy is negligible), confirming lossless 24 kHz PCM16 scores strictly
    above 32 kbps lossy Opus under one uniform row-blind `min_visqol_mos` Clean
    floor in `profiles/voice-epoch-1/policy.toml`.
- **Single schema bump & verification:**
  - Bump Voice `SCHEMA_VERSION` from `5` to `6` in `grader/voice/report.py`
    (retaining `SUPPORTED_SCHEMA_VERSIONS = (1, 2, 3, 4, 5, 6)`, `EPOCH = 1`)
    and set `schema_version = 6` in `profiles/voice-epoch-1/policy.toml` (and
    update `runner/test_voice.py` / `grader/test_voice.py`).
  - Add unit and negative tests in `grader/test_voice.py` and
    `runner/test_voice.py` covering Opus VOIP, WSOLA, real Opus PLC / comfort
    noise rejection, negative `speaker_clock` AEC with `acoustic_delay_ms = 80`,
    truncated `audio.wav` ERLE rejection, `far_lead_ms` tolerance enforcement,
    and 24 kHz PCM16 vs 32 kbps Opus ViSQOL ordering.
  - Run `just check`, `just ci`, and `quest gate grader/voice-calibrate --verify`
    (expecting only the tracked `caller-turn-02` `"Van"` → `"Fan"` failure until
    `oracle-pin-and-corpus-regression.md` lands).

## Closes

- [moq-dev/bench#57](https://github.com/moq-dev/bench/issues/57)
- [moq-dev/bench#58](https://github.com/moq-dev/bench/issues/58)

## Related

- [moq-dev/bench#8](https://github.com/moq-dev/bench/issues/8) - parent Voice AI corpus and grader issue
- [moq-dev/bench#51](https://github.com/moq-dev/bench/pull/51) - Chrome WebRTC Voice adapters waiting on #57 and #58
- [moq-dev/bench#52](https://github.com/moq-dev/bench/pull/52) - MoQ JS Voice adapters (update `far_lead_ms` from policy)
- [moq-dev/bench#53](https://github.com/moq-dev/bench/pull/53) - WebSocket TCP Voice adapters waiting on uniform downlink ViSQOL
- [moq-dev/bench#54](https://github.com/moq-dev/bench/pull/54) - LiveKit SFU & Pion Voice adapters waiting on #57 and #58
