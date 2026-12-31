# [M] Add missing grader randomized oracles and gate alignment and downlink fixes to staged epochs

## Goal

Close the five highest-value randomized oracle and property-test gaps across
`grader/test_oracles.py` and `grader/test_voice_oracles.py`, and fix three
verified grader scoring bugs—`align._spliced()` ignoring clock stalls on voiced
speech, `score_downlink()` using `active.any()` instead of `_active_steps()`,
and empty-WAV vs all-zero-WAV uplink `underruns` disagreement—strictly gated to
staged/new epochs (`AGENTS.md` Rule 6) so published Epoch 1 and Voice Epochs
1, 3, and 4 remain immutable forever.

## Plan

Decided 2026-12-31 (orchestrator, `/quest-plan` from repo-wide read-only bug
hunt):

- ✅ Gate the `_spliced()` clock-stall fix to staged A/V Epoch 2+ (and Voice
  Epoch 5+) and gate the `score_downlink()` `_active_steps()` and empty-WAV
  uplink `underruns` fixes to Voice Epoch 5+ (never touching immutable A/V Epoch
  1 or Voice Epochs 1/3/4, since Voice Epoch 4 is already rehearsed in PR
  `#339` awaiting cutover) (rejected: applying formula changes unconditionally
  and breaking Rule 6 immutability or invalidating Voice Epoch 4 calibration).
- ✅ Add periodic/voiced synthetic speech generators alongside white noise in
  `grader/test_oracles.py` and `grader/test_voice_oracles.py` so `_spliced()`
  is genuinely exercised by randomized ground-truth oracles (rejected: relying
  on white-noise-only fixtures where `_spliced()` never triggers).

Implementation steps:

- **Epoch-gated grader correctness fixes** (`AGENTS.md` Rule 6):
  - **`grader/voice/align.py:231-249,321` (`_spliced()` clock-stall bug)**:
    pass `clock`, `round_wait`, and an epoch-gated `check_splice_clock` flag
    (enabled for A/V Epoch 2+ and Voice Epoch 5+, `False` for A/V Epoch 1 and
    Voice Epochs 1–4) into `_spliced()`. When enabled, refuse to interpolate a
    missing 10 ms step across a `>= 2 ms` clock stall (verify
    `audio.unbroken(clock, pos, round_wait=round_wait)` and unbroken span
    between `matches[before]` and `matches[after]`) so genuinely dropped
    packets during voiced speech cannot earn false coverage and pre-stall
    latency credit.
  - **`grader/voice/score.py:365` (`score_downlink()` grid consistency)**:
    gated to Voice Epoch 5+ (schema version >= next staged Voice schema), build
    `received` from `steps[tick]` (`_active_steps(active)`, `>= 50%` active)
    instead of `active[tick * audio.STEP : (tick + 1) * audio.STEP].any()`,
    matching `speech_coverage_pct`, `_interruptions()`, and uplink's
    `end_of_turn_ms` grid so `ttfa_ms` / `added_delay_ms` can never anchor to a
    sub-threshold pre-onset bleed tick or appear non-null when
    `speech_coverage_pct == 0.0`.
  - **`grader/voice/score.py:288` (empty-WAV vs all-zero-WAV uplink
    `underruns`)**: gated to Voice Epoch 5+, remove the `if len(capture)`
    short-circuit that returns `underruns = 0` for empty uplink WAVs while
    all-zero WAVs get `underruns = N` from `_interruptions()` (which already
    handles `len(capture) == 0`), keeping native and browser stacks scored
    identically on a 100% uplink outage.
- **Add the five missing randomized oracle & property test suites**:
  1. **Voice `_interruptions()` randomized oracle**
     (`grader/test_voice_oracles.py`): independent sample-grid ground-truth
     oracle over random speech/pause masks, queue-drain latency drops,
     pause/speech boundary stalls, and clock jitter verifying both
     `silence_pct` and `underruns` (matching A/V `Sound.test_silence`).
  2. **Voice `score_downlink()` randomized oracle**
     (`grader/test_voice_oracles.py`): randomized oracle testing
     `burst_origin_ms != clock_origin_ms`, origin-shift invariance, leading and
     boundary speech ticks, mid-reply stalls followed by catch-up, and
     `0 <= added_delay_ms <= max(latency) - min(latency)`.
  3. **Voiced/periodic `_spliced()` and `local_peaks` vs `full_peaks`
     randomized oracle** (`grader/test_oracles.py` &
     `grader/test_voice_oracles.py`): synthetic pitched/periodic voiced speech
     oracle proving (a) legitimate pitch-period crossfades without stalls still
     pass, (b) dropped packets across `>= 2 ms` clock stalls are rejected when
     `check_splice_clock=True` and unchanged on legacy epochs, and (c)
     `full_scan_blocks=0` vs `10**9` equivalence holds across randomized
     latency jumps, blackouts, and looped speech.
  4. **Text normalizer & windowed transcript property/oracle tests**
     (`grader/test_voice_oracles.py`): property tests for `normalize()`
     idempotence (`normalize(" ".join(normalize(s))) == normalize(s)`),
     `word_errors()` symmetry/triangle-inequality/reconstruction axioms, and a
     randomized oracle for `_rebind_scores()` and `_double_talk_text()` across
     BPE splits, multi-word entities straddling window boundaries, transit
     latency shifts, and out-of-window hallucinations.
  5. **`perceptual.artifacts()`, `audio.visqol()` span stitching, and empty A/V
     audio end-to-end tests** (`grader/test_oracles.py` &
     `grader/test_golden.py`): randomized property tests for `clicks` /
     `buzz_ms` (gain/shift invariance, 1 ms refractory merging, boundary
     lengths around `2 * span` and `128 * 64`), multi-splice `audio.visqol()`
     oracle verifying equal `ref.wav`/`deg.wav` lengths and alignment across
     consecutive overlaps and gaps, and an end-to-end `grade()` /
     `audio.measure()` / `evidence.render()` test with completely empty A/V
     audio (`len(pcm) == 0`, `"audio": []`).
- Run `just check` and `just ci`.

## Related

- [Lock published schemas, fix grader dispatch and validation bugs, and unify registries](/quest/m3/lock-published-schemas-and-unify-grader-registries.md) - companion formula-neutral grader/registry cleanup and `LOCK.json` hardening
- [Verify Epoch 2 HLS, QMux WebSocket, latency budgets, and TCP bufferbloat](/quest/m4/verify-epoch-2-hls-ws-and-bundle.md) - activates A/V Epoch 2 (`check_splice_clock=True`)
- [Stage Voice Epoch 5 competing-TCP bufferbloat scenarios](/quest/m5/voice-epoch-5-bufferbloat.md) - activates Voice Epoch 5 staged formula fixes
