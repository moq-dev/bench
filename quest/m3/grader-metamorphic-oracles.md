# [M] Add property-based and metamorphic ground-truth oracles for graders and netem

## Goal

Supplement hand-written golden unit tests with deterministic randomized
property-based and metamorphic ground-truth oracles covering A/V grading math,
Voice alignment/lateness/DSP/AEC math, and live Linux `tc netem` kernel
rate/queue/loss/step invariants—adding zero Nix dependencies and editing only
test modules and `quest.toml` so it runs immediately without touching frozen
A/V production paths.

## Plan

Decided 2026-12-29 (maintainer, `/quest-plan`):

- ✅ Add deterministic property-based and metamorphic ground-truth oracles for
  graders and `tc netem` now (in parallel with A/V Epoch 1 launch, touching
  only test files and `quest.toml`), keeping `verify_seed()`/`unpack.py`
  mutation fuzzing in a separate quest gated on `#272` and `#276` (rejected:
  rely solely on hand-written golden snapshots; add a new Nix dependency to
  `flake.nix` during the A/V launch freeze).

Implementation steps:

- **Deterministic seeded property runner (zero new Nix deps)**:
  - Use fixed-seed `random.Random` + `numpy.random.Generator` property loops
    (e.g., 50–200 randomized cases per invariant, logging the failing seed and
    case inputs on assertion failure) so PR tests stay fast (<10 s total),
    100% deterministic across runs, and require zero `flake.nix` changes.
- **A/V grader metamorphic & ground-truth oracles (`grader/test_oracles.py`,
  PR tier)**:
  - **Clock-origin invariance**: adding an arbitrary offset `Δ` to `origin_ms`
    and all video/audio `capture_ms` leaves all latency percentiles,
    `freeze_pct`, `max_freeze_ms`, `cadence_jitter_ms`, `effective_fps`,
    `startup.*`, and `av_sync.*` invariant within `1e-6`.
  - **Video presentation oracle**: generate randomized frame schedules
    (variable base delay, random drops, repeated frames, unreadable corrupted
    barcodes, stalls straddling `warmup_s`, gaps straddling the `183⅓ ms`
    freeze threshold) and verify `grader/video.py` recovers exact
    `frames_received_pct`, `freeze_pct`, `max_freeze_ms`, `cadence_jitter_ms`,
    `effective_fps <= 30.0`, `p50 <= p95 <= p99`, and `unreadable_frames`
    against an independent reference implementation.
  - **Audio & lip-sync oracle**: generate randomized audio/video transit
    offsets and playout gaps, checking the 2 ms gap threshold directly against
    `grader/audio.py:materialize_playout()` and step-matching coverage (while
    modeling `silence_pct` and `underruns` with `interruptions()`'s 10 ms
    energy bins, where a bin is quiet only when its total energy falls below
    `STEP * 32**2`), and verify `lip_sync_ms` ordering (`p05 <= p50 <= p95 <=
    p99`, `within_10ms_pct <= within_45ms_pct`).
  - **Dynamic recovery oracle**: synthesize randomized drop + step-up schedules
    with known return-to-720p and return-to-latency instants and verify
    `video.recovery.{time_to_720p_ms, time_to_latency_ms}` matches the
    independent 1 s / 15-frame window definition.
- **Voice grader metamorphic & ground-truth oracles
  (`grader/test_voice_oracles.py`, PR tier)**:
  - **Alignment, lateness, and anti-gaming invariants**: generate randomized
    multi-blackout schedules, variable latency jumps, burst arrivals vs. 1×
    playout, and trailing cutoffs `< 200 ms` vs. `>= 200 ms`; verify
    `origin_ms` invariance, `speech_arrived_ms <= end_of_turn_ms` whenever
    present, `(end_of_turn_ms is None) == (speech_arrived_ms is None)`,
    monotonic coverage reduction as more active speech is dropped, and zero
    false credit for repeated prior packets or noise-filled gaps.
  - **Perceptual/DSP meter laws**: across randomized gain scales `g ∈ (0.05,
    0.9]`, verify `loudness_lufs` and `true_peak_dbtp` shift by
    `20 * log10(g) ± 0.15 dB`, `clipped_samples` increases monotonically once
    peaks cross full scale, and clean pilot-cancelled waveforms score zero
    false `clicks`.
  - **AEC room monotonicity oracle**: across randomized `far_lead_ms`, echo
    gains, linear echo removal, and pure amplitude ducking, verify `erle_db`,
    `false_barge_in_rate_pct`, and `speech_coverage_pct` obey exact
    monotonicity and expose ducking through paired coverage.
- **Live Linux `tc netem` kernel differential oracle
  (`runner/test_netem_oracle.py`, gate tier / `phase = "fast"`)**:
  - Across randomized valid `(rate_bps, delay_ms, jitter_ms, loss, queue_ms,
    step)` parameters in unprivileged two-netns `veth`:
    - Verify `tc -j -s qdisc show` readback matches exact configured `seed`,
      `delay`, `loss`, `rate`, and `tbf` byte-bounded `limit`.
    - Send paced UDP probes across the impaired `veth` and assert measured RTT
      respects the configured delay floor, delivered throughput respects `rate`
      within measurement tolerance, and `clsact` pre-drop offered bytes satisfy
      `offered_bytes + netns.FRAME >= delivered_bytes + backlog_delta`.
    - Apply live in-place profile `change` steps mid-flow and assert monotonic
      qdisc byte counters and exact kernel parameter updates without qdisc
      replacement.
- **Fail loud on real bugs**: if any oracle uncovers a genuine bug in frozen
  A/V production code, do not weaken the oracle—file an issue and mark only
  that specific failing invariant with a tracked issue link for post-launch
  fixing.
- **Register in `quest.toml` & validate**:
  - Add `[tests.grader-oracles]`, `[tests.voice-oracles]` (PR tier), and
    `[tests.netem-oracle]` (gate tier, `phase = "fast"`) to `quest.toml`,
    confirming `test_cache.py`, `just check`, and `just ci` pass cleanly.

## Hosts

- linux - live two-netns `tc netem` oracle and grader test suites run on Linux

## Related

- [Fuzz unified verify_seed(), publish/unpack.py, and host/registry validators](/quest/m3/verifier-and-unpack-fuzzing.md) - sibling fuzzing suite over verification boundaries
- [Make Voice grading fail-closed, stamp A/V atomically, and lock published epochs](/quest/m3/fail-closed-grader-and-epoch-locks.md) - hardens Voice grader missing-input handling
