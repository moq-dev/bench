# [L] Add post-launch conferencing AEC room stress suite

## Goal

Add a post-launch conferencing AEC stress suite (`voice-epoch-2`, leaving
locked `voice-epoch-1` untouched) exercising four real-world `hang.live`-grade
acoustic failure modes — reverberant rooms (`rir-large-room`), loud non-linear
laptop speakers (`+10 dB` ENR with deterministic `tanh` saturation), speaker/mic
clock skew with a mid-call acoustic delay jump, and lossy downlink corrupting
the far-end render reference — scored with AECMOS-48k, ERLE, false barge-in,
double-talk WER/entity accuracy, clicks/buzz, True Peak, and DNSMOS P.835.

Non-goals: modifying locked `voice-epoch-1` profiles, formulas, or corpus
assets; delaying `bench.moq.dev` or `bench.moq.dev/voice` launch; adding
custom AEC or frame-dropping hacks to any adapter; or blocking this suite on
upstream `moq` `0.24` Rattle `kodecs-aec` (browser WebRTC/LiveKit contenders
already run AEC3 and MoQ JS serves as the uncancelled baseline until `0.24`
lands).

## Plan

Decided 2026-12-25 (maintainer, `/quest-plan`):

- ✅ Keep `voice-epoch-1` unblocked and launch-ready on its single linear
  small-room `scenarios.aec`, and track harder `hang.live`-grade conferencing
  AEC stress scenarios as a concrete post-launch `m3` quest targeting
  `voice-epoch-2` (rejected: mutating `voice-epoch-1` before launch; dropping
  harder conferencing AEC scenarios; leaving them only as an informal issue).

### Why `voice-epoch-1`'s single AEC scenario is not enough for conferencing

`profiles/voice-epoch-1/policy.toml` runs one linear small-room AEC scenario
(`rir-small-room`, fixed `80 ms` delay, `0 dB` ENR, `1 ms` clean link). Real
multi-party conferencing (`hang.live`) routinely breaks AEC on four harder
conditions that `adapters/chromium/room.py` and `grader/voice/rir.py` do not
yet exercise:

1. **Long reverberation (`aec-large-room`)**: `rir-large-room` is already
   pinned in the Voice corpus (`grader/stamp.py:42`), yet unused in
   `policy.toml`. Short adaptive filters leak late reverb tails during
   double-talk.
2. **Loud non-linear laptop speakers (`aec-loud-nonlinear`)**: `+10 dB` ENR
   with soft-saturation speaker distortion (`tanh(drive * x) / tanh(drive)`,
   `drive = 2.0`), which breaks linear-only adaptive filters that never model
   harmonic distortion.
3. **Independent speaker/mic clock skew + delay jump (`aec-delay-jump-drift`)**:
   constant `+80 ppm` capture/render clock drift plus a mid-call `+40 ms`
   acoustic delay jump at `t = 3.0 s` (matching Bluetooth/USB headset buffer
   reschedules and independent Web Audio playback/capture `AudioContext` clocks
   in browsers).
4. **Lossy far-end downlink (`aec-lossy-downlink`)**: `30 ms` one-way delay
   with `5%` bursty downlink packet loss feeding the simulated speaker, proving
   that the post-gain render tap accurately reflects far-end concealment /
   gaps rather than feeding stale pre-loss audio to the AEC reference.

### Implementation steps

1. **Extend room simulator & reference echo synthesis (`adapters/chromium/room.py`, `grader/voice/rir.py`)**:
   - Keep `voice-epoch-1`'s existing `synthesize_echo()` and `Room.render()`
     behavior byte-identical when new optional parameters are absent/zero.
   - Add optional deterministic parameters shared between
     `adapters/chromium/room.py` (live PulseAudio room) and
     `grader/voice/rir.py` (grader reference echo):
     - `nonlinear_drive: float = 0.0`: when `> 0`, apply normalized
       `tanh(drive * x) / tanh(drive)` to normalized speaker samples before
       RIR convolution (modeling speaker amplifier/transducer saturation).
     - `clock_drift_ppm: float = 0.0` and `delay_jump: { at_ms: int, delta_ms: int } | None`:
       apply deterministic fractional-sample resampling (`1 + ppm * 1e-6`) and
       a smooth sample-exact delay-line expansion at `at_ms` in both the live
       room simulator and the grader's reference echo so `derive_masks()` and
       `score_aec()` / `score_aecmos()` stay sample-aligned without leaking
       ground truth to adapters.
   - Enforce anti-bypass invariants (`AGENTS.md` Rule 2): the room simulator
     applies these distortions strictly inside the runner-owned acoustic loop
     between `speaker` and `microphone` pipes; adapters never learn the RIR,
     `nonlinear_drive`, `clock_drift_ppm`, or `delay_jump`.

2. **Add `profiles/voice-epoch-2/policy.toml` (epoch = 2) and runner support**:
   - Copy `voice-epoch-1`'s locked policy into `profiles/voice-epoch-2/policy.toml`
     with `epoch = 2`, `schema_version = 1`, keeping all existing scenarios and
     adding the four conferencing AEC stress scenarios (`kind = "aec"`):
     - `[scenarios.aec-large-room]`: `rir_asset_id = "rir-large-room"`,
       `acoustic_delay_ms = 80`, `far_lead_ms = 1000`, `enr_db = 0`, `1 ms` link.
     - `[scenarios.aec-loud-nonlinear]`: `rir_asset_id = "rir-small-room"`,
       `acoustic_delay_ms = 80`, `far_lead_ms = 1000`, `enr_db = 10`,
       `nonlinear_drive = 2.0`, `1 ms` link.
     - `[scenarios.aec-delay-jump-drift]`: `rir_asset_id = "rir-small-room"`,
       `acoustic_delay_ms = 80`, `far_lead_ms = 1000`, `enr_db = 0`,
       `clock_drift_ppm = 80`, `delay_jump_at_ms = 3000`,
       `delay_jump_delta_ms = 40`, `1 ms` link.
     - `[scenarios.aec-lossy-downlink]`: `rir_asset_id = "rir-small-room"`,
       `acoustic_delay_ms = 80`, `far_lead_ms = 1000`, `enr_db = 0`,
       `up = { delay = "30ms" }`,
       `down = { delay = "30ms", loss = 0.05, correlation = 0.25 }`.
   - Generalize `runner/voice/matrix.py` and `runner/voice/run.py` to read
     per-scenario AEC keys (instead of assuming a single global
     `POLICY["scenarios"]["aec"]`), verify per-scenario `impairment.report.json`
     for `aec-lossy-downlink` (confirming real downlink loss crossed `veth`),
     and support selecting epoch 2 without breaking epoch-1 replay/validation
     in `publish/` and `site/`.

3. **Grade & display multi-scenario AEC results (`grader/voice/`, `publish/`, `site/`)**:
   - Update `grader/voice/score.py` to pass each scenario's optional
     `nonlinear_drive`, `clock_drift_ppm`, and `delay_jump_*` metadata into
     `synthesize_echo()`, scoring every AEC stress scenario with `erle_db`,
     `false_barge_in_rate_pct`, `double_talk_wer`, `entity_accuracy_pct`,
     `speech_coverage_pct`, `aecmos_echo`, `aecmos_deg`, `clicks`, `buzz_ms`,
     `true_peak_dbtp`, `clipped_samples`, `loudness_lufs`, and `dnsmos_*`.
   - Add scenario labels/descriptions to `publish/voice.json`, epoch-2 schema
     support in `site/src/lib/data.ts` (`KNOWN.voice[2]`) and
     `publish/voice.py` (never mixing epoch 1 and epoch 2 runs in one view,
     per `AGENTS.md` Rule 5-6), and update `publish/synthetic_voice.py` so the
     site renders all five AEC rooms cleanly under the Echo group picker.

4. **Verification**:
   - Add unit tests in `grader/test_voice.py` and `runner/test_voice.py`
     proving live `Room` output matches offline `synthesize_echo()` across
     non-linear drive, clock drift, and delay jump, and proving a linear-only
     canceller degrades measurably on `aec-loud-nonlinear` and
     `aec-delay-jump-drift` in `aecmos_echo` / `erle_db`.
   - Extend `grader/voice/calibrate.py` with synthetic-room checks for the
     four new acoustic distortions.
   - Run live headless Chromium smoke captures on `webrtc-chrome-default` and
     `moq-js-direct` across the four new AEC scenarios, plus `just check` and
     `just ci`.

## Hosts

- linux - PulseAudio pipe-room simulator, Linux netns impairment, and `just ci` run on Linux

## Required

- [Add zero-human perceptual audio, artifact, and AECMOS-48k graders](/quest/m0/perceptual-audio-and-aecmos-graders.md) - provides AECMOS-48k, DNSMOS P.835, clicks/buzz, and True Peak scoring required by these stress rooms
- [Publish the first Voice run on bench.moq.dev/voice](/quest/m2/voice-site-and-schedule.md) - locks `voice-epoch-1` before opening `voice-epoch-2`

## Related

- [moq-dev/moq#14139](https://github.com/moq-dev/moq/issues/14139) - upstream browser AEC3 + Opus PLC/FEC via native-Rattle `kodecs` (will turn MoQ JS from uncancelled baseline into an active AEC contender here)
- [moq-dev/kodecs#582](https://github.com/moq-dev/kodecs/issues/582) - native-Rattle `kodecs-aec` (AEC3, NS, AGC2, soft-knee limiter)
- [moq-dev/hang.live#253](https://github.com/moq-dev/hang.live/issues/253) - downstream conferencing audio fixes (`steer()` pan clicks, shared AudioContext, soft limiter)
