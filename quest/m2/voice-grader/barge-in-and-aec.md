# [M] Voice AI barge-in speaker-silence and synthetic-RIR AEC graders

## Goal

Extend `grader/voice/` with black-box barge-in speaker-silence stop latency
grading (acoustic user barge-in onset to captured speaker silence) and
synthetic-RIR double-talk Acoustic Echo Cancellation (AEC) grading (ERLE dB,
false barge-in rate, and double-talk WER via pinned Parakeet TDT 0.6B v2),
ingesting orchestrator-measured post-interrupt wire bytes at the report
boundary rather than measuring bytes from audio.

## Plan

Decided 2026-12-18 (maintainer, `/quest-import` on
[moq-dev/bench#8](https://github.com/moq-dev/bench/issues/8)): ✅ keep
post-interrupt wire-byte attribution at the orchestrator boundary while
`grader/voice/` scores black-box acoustic captures and raw paired metrics
(rejected: audio-only wire-byte estimation; opaque composite latency formula).

Implementation steps:

- **Barge-in speaker-silence stop latency scorer:**
  - Consume `barge_in_onset_ms` (caller barge-in speech onset on the shared
    monotonic clock) and captured downlink speaker PCM + `timestamps.json`.
  - Measure `barge_in_stop_ms`: elapsed time from acoustic barge-in onset until
    captured speaker energy drops and stays below the silence RMS floor
    (reusing `grader/audio.py`'s 10 ms RMS windowing and requiring sustained
    silence).
  - Record `barge_in_post_stop_leak_ms` (any residual speech energy after
    initial silence) and attach orchestrator-supplied
    `post_interrupt_wire_bytes` when provided in run metadata (`null` when the
    scenario is not a barge-in run).
- **Synthetic-RIR double-talk AEC helper & scorer (`grader/voice/rir.py`):**
  - Provide a deterministic convolution utility that convolves far-end speaker
    audio through a pinned real RIR from `corpus.json` plus fixed
    speaker-to-mic acoustic delay and mixes it with near-end caller speech at
    calibrated Echo-to-Near-End Ratio (ENR) for virtual-mic playback.
  - Score **ERLE (dB)** during far-end-only segments
    (`10 * log10(echo_in_power / residual_echo_out_power)`), **false barge-in
    rate** (fraction of far-end-only windows where residual echo exceeds the
    deterministic speech/VAD trigger or yields non-empty ASR tokens), and
    **double-talk WER**, `entity_accuracy_pct`, and `speech_coverage_pct` using
    the pinned `sherpa-onnx` Parakeet TDT 0.6B v2 oracle during overlapping
    near-end + far-end speech.
- **Evidence integration:**
  - Annotate barge-in onset/silence boundaries and AEC far-end/residual-echo/
    double-talk intervals in `voice-timeline.jsonl` and `comparison.mp4`.
- **Unit & negative tests (`quest.toml` `pr` tier):**
  - Synthetic barge-in captures with known 120 ms and 850 ms stop delays assert
    exact `barge_in_stop_ms` within ±10 ms and flag post-stop audio leaks.
  - Synthetic RIR captures verify zero-AEC pass-through (ERLE ≈ 0 dB, high
    false barge-in rate) vs ideal echo-cancelled capture (high ERLE dB, 0%
    false barge-in, low double-talk WER).

## Required

- [Voice AI uplink ASR, TTS-burst, and IP-rebind grader](/quest/m2/voice-grader/uplink-and-tts.md) - `voice-epoch-1` schema, pinned `sherpa-onnx` Parakeet TDT 0.6B v2 oracle, and playable clip renderer

## Related

- [moq-dev/bench#8](https://github.com/moq-dev/bench/issues/8) - parent Voice AI corpus and grader issue
