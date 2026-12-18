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

- **Barge-in speaker-silence stop latency & post-interrupt wire-byte scorer:**
  - Consume `barge_in_onset_ms` (caller barge-in speech onset on the shared
    monotonic clock) and captured downlink speaker PCM + `timestamps.json`.
  - Measure `barge_in_stop_ms`: elapsed time from acoustic barge-in onset until
    captured speaker energy drops and stays below the silence RMS floor
    (reusing `grader/audio.py`'s 10 ms RMS windowing and requiring sustained
    silence).
  - Record `barge_in_post_stop_leak_ms` (any residual speech energy after
    initial silence). When the orchestrator supplies a monotonic-clock
    cumulative per-direction byte time series (`wire_bytes_series.jsonl`),
    interpolate the downlink wire-byte delta between `barge_in_onset_ms` and
    the grader's computed `barge_in_stop_ms` as `post_interrupt_wire_bytes`
    (plus `post_interrupt_tail_wire_bytes` from `barge_in_onset_ms` to end of
    downlink drain), leaving both `null` on non-barge-in runs.
- **Synthetic-RIR double-talk AEC loop contract & scorer (`grader/voice/rir.py`):**
  - Require every browser AEC adapter to run a **live render-tap echo loop**:
    convolve the contender's actual rendered far-end speaker audio in real time
    through a pinned real RIR from `corpus.json` plus a fixed speaker-to-mic
    acoustic delay, mix with near-end caller speech at calibrated
    Echo-to-Near-End Ratio (ENR), and feed that into the virtual microphone
    while recording the actual rendered far-end PCM. Never pre-mix offline
    reference audio into the mic file (fixed offline offsets ignore transport
    and jitter-buffer latency, starving AEC3 of its matching render reference).
  - Provide the shared deterministic RIR convolution kernel and offline scorer
    in `grader/voice/rir.py`, computing `echo_in_power` from the contender's
    actual captured far-end render signal convolved with the RIR.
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
