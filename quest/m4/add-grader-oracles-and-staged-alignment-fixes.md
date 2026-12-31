# [M] Add missing grader randomized oracles and gate A/V Epoch 2 alignment fix

## Goal

Close the five highest-value randomized oracle and property-test gaps across
`grader/test_oracles.py` and `grader/test_voice_oracles.py`, and fix
`align._spliced()` ignoring clock stalls during voiced speech strictly gated to
staged A/V Epoch 2+ (`AGENTS.md` Rule 6) before A/V Epoch 2 cuts over, keeping
published A/V Epoch 1 and Voice Epochs 1, 3, and 4 immutable forever.

## Plan

Decided 2026-12-31 (orchestrator, `/quest-plan` from repo-wide read-only bug
hunt):

- ✅ Gate this quest's `_spliced()` clock-stall fix to staged A/V Epoch 2+
  (required by `/quest/m4/verify-epoch-2-hls-ws-and-bundle.md` so it lands
  before A/V Epoch 2 cuts over) and split all Voice Epoch 5+ grader formula
  fixes into `/quest/m5/voice-epoch-5-grader-fixes.md` (ordered after Voice
  Epoch 5 is staged and before `verify-voice-epoch-5`), keeping immutable A/V
  Epoch 1 and Voice Epochs 1, 3, and 4 untouched per `AGENTS.md` Rule 6
  (rejected: gating uncreated Voice Epoch 5 branches in `m4` or leaving Epoch 2
  cutover ordering unenforced).
- ✅ Bump the staged A/V `SCHEMA_VERSION` with the Epoch 2+ scoring change and
  update its schema projection and tests together, because the new formula is
  an immutable Rule 6 scoring change rather than a test-only oracle.
- ✅ Add periodic/voiced synthetic speech generators alongside white noise in
  `grader/test_oracles.py` and `grader/test_voice_oracles.py` so `_spliced()`
  is genuinely exercised by randomized ground-truth oracles (rejected: relying
  on white-noise-only fixtures where `_spliced()` never triggers).

Implementation steps:

- **A/V Epoch 2+ `_spliced()` clock-stall fix** (`AGENTS.md` Rule 6):
  - In `grader/voice/align.py:231-249,321`, pass `clock`, `round_wait`, and a
    keyword flag `check_splice_clock: bool = False` into `locate()` /
    `_spliced()`.
  - Enable `check_splice_clock=True` for A/V Epoch 2+ in `grader/audio.py` /
    `grader/grade.py` (leaving `False` for immutable A/V Epoch 1 and Voice
    Epochs 1–4; Voice Epoch 5+ enables it in
    `/quest/m5/voice-epoch-5-grader-fixes.md`).
  - When `check_splice_clock=True`, refuse to interpolate a missing 10 ms step
    across a `>= 2 ms` clock stall (verify
    `audio.unbroken(clock, pos, round_wait=round_wait)` and an unbroken span
    between `matches[before]` and `matches[after]`) so genuinely dropped
    packets during voiced speech cannot earn false coverage and pre-stall
    latency credit.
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

## Required

- [Verify and cut over to Voice Epoch 4](/quest/m3/verify-voice-epoch-4.md) - freezes grader inputs until the rehearsed Epoch 4 cutover completes

## Related

- [Lock published schemas, fix grader dispatch and validation bugs, and unify registries](/quest/m3/lock-published-schemas-and-unify-grader-registries.md) - companion formula-neutral grader/registry cleanup and `LOCK.json` hardening
- [Verify Epoch 2 HLS, QMux WebSocket, latency budgets, and TCP bufferbloat](/quest/m4/verify-epoch-2-hls-ws-and-bundle.md) - requires this quest before A/V Epoch 2 cutover
- [Gate Voice Epoch 5 alignment, downlink grid, underruns, and AEC timeline fixes](/quest/m5/voice-epoch-5-grader-fixes.md) - enables `check_splice_clock=True` and Voice formula fixes once Voice Epoch 5 is staged
