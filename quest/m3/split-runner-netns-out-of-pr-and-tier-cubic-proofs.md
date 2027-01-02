# [S] Split Linux netns tests out of PR runner suites and tier 20 s Cubic trough proofs async

## Goal

Cut PR-tier `[tests.voice-runner]` from 56.3 s down to `< 6 s` and
`[tests.runner]` from 30.2 s down to `< 5 s`, cut `gate`-tier
`[tests.cross-traffic]` from 39–61 s down to `< 5 s`, and keep `just check`
100% free of live Linux `unshare`/`tc netem` and real-OS sleep/contention
captures — without dropping a single netns, contention, or Cubic bufferbloat
invariant.

## Plan

Decided 2027-01-02 (maintainer & orchestrator, `/quest-plan` for Vision update
`kixel-ai/quest#3220` grounded in ClickHouse telemetry and method-level
profiling):

- ✅ Split Linux-only live netns and real-OS contention tests out of PR-tier
  `runner/test_voice.py` (**50.0 s / 89%** of 56.27 s total) and
  `runner/test_runner.py` (**~25 s / 83%** of 30.19 s total) into Linux-only
  `tier = "gate"` suites (`voice-netem` and `runner-netem`) and parallelize
  their independent `unshare` captures, keeping `just check` purely fast
  cross-platform unit/contract tests (`< 30 s` total).
- ✅ Split `runner/test_cross_traffic.py` (`39–61 s` in `gate`, running
  `20 s + 20 s + 12 s = 52 s` of real-time Cubic netns loops serially) across
  all three tiers by cost:
  - `pr`: pure unit + 500-seed property tests (`CrossTrafficSchema`,
    `CrossTrafficCounters`, `TroughTrackerTests`, `< 0.5 s`),
  - `gate`: shortened `clsact` media/cross-traffic counter isolation smoke
    (`test_media_clsact_counters_isolate_zero_media`, ~3 s),
  - `nightly` (`release-gate`): the two full 20 s real-time Cubic steady-state
    trough proofs (`test_cubic_fills_a_byte_bounded_fifo`,
    `test_downlink_cubic_uses_the_peer_namespace`), run **in parallel** across
    independent `unshare -Urmn` namespaces (~21 s instead of 40 s).

Implementation steps:

- **Split `@on_linux` live netns captures out of `runner/test_voice.py`
  (`runner/test_voice.py`, `runner/test_voice_netem.py`, `quest.toml`)**:
  - Move the `@on_linux` live netns tests (`test_run_voice_media_paths` 22.04 s,
    `test_the_grader_hears_the_shared_speaker` 8.33 s,
    `test_aec_runs_require_the_locked_lead` 5.77 s,
    `test_first_voice_seed_pins_versions_across_capture_and_resume` 4.49 s,
    `test_contended_capture_is_void`,
    `test_resume_rechecks_contention_with_matching_receipts`,
    `test_stalled_caller_audio_is_void`, and any remaining `@on_linux`
    subprocesses in `VoiceRunner`) into `runner/test_voice_netem.py`
    (`tier = "gate"`, `os = ["linux"]`).
  - Parallelize the independent netns captures inside
    `test_run_voice_media_paths` (3 adapters × seeds via `ThreadPoolExecutor`,
    cutting 22.0 s → ~4–5 s) and `test_the_grader_hears_the_shared_speaker`
    (6 independent captures via `ThreadPoolExecutor`, cutting 8.3 s → ~2 s),
    and remove the duplicate `test_the_staged_epoch_keeps_the_same_contract`
    subprocess if `prune-voice-epoch-3-compat.md` has already retired staged
    Epoch 4 (or keep only the pure unit checks in PR and the single netns
    check in `voice-netem`).
- **Split Linux `Netns` & real-OS `RunQueue` tests out of `runner/test_runner.py`
  (`runner/test_runner.py`, `runner/test_runner_netem.py`, `quest.toml`)**:
  - Extract the Linux-only `Netns` (`~16 s`) and real-OS kernel sleep/contention
    `RunQueue` (`~9 s`) tests from `runner/test_runner.py` into
    `runner/test_runner_netem.py` under a new `[tests.runner-netem]` task
    (`tier = "gate"`, `phase = "fast"`, `os = ["linux"]`), keeping all pure
    unit/mock `RunQueue`, `Runner`, `FlowEvidence`, `Phases`, `Commands`,
    `Stamped`, and `Launch` tests in `[tests.runner]` (`tier = "pr"`).
  - Run independent `unshare` subtests inside `test_runner_netem.py`
    concurrently where safe (respecting `host.py` contention tests that require
    uncontended CPU timing).
- **Split and parallelize `runner/test_cross_traffic.py`
  (`runner/test_cross_traffic.py`, `runner/test_cross_traffic_live.py`,
  `quest.toml`)**:
  - Keep `CrossTrafficSchema`, `CrossTrafficCounters`, and
    `TroughTrackerTests` in `runner/test_cross_traffic.py` under a new
    `tier = "pr"` `[tests.cross-traffic-unit]` task (`< 0.5 s`, cross-platform).
  - Keep a fast `clsact` media-isolation live check (`stop = "3s"` instead of
    `"12s"`, verifying the exact same media byte accounting and zero-media
    isolation) in `tier = "gate"` `[tests.cross-traffic]` (`os = ["linux"]`,
    `~4 s`).
  - Move the two 20 s Cubic steady-state trough proofs
    (`test_cubic_fills_a_byte_bounded_fifo`,
    `test_downlink_cubic_uses_the_peer_namespace`) into
    `[tests.cross-traffic-trough]` (`tier = "nightly"`, `os = ["linux"]`),
    executing both independent `unshare -Urmn` proofs concurrently via
    `ThreadPoolExecutor`.
- **Verification**:
  - Update `test_cache.py` and `quest.toml` for all new/split tasks.
  - Measure before/after wall times for `runner`, `voice-runner`,
    `runner-netem`, `voice-netem`, `cross-traffic-unit`, `cross-traffic`, and
    `cross-traffic-trough` via `quest gate`.
  - Run `just check` and `just ci` (plus `quest test --only cross-traffic-trough`).

## Hosts

- linux - exercises Linux netns, `tc netem`, and Cubic cross-traffic tasks

## Required

- [Verify and cut over to Voice Epoch 4](/quest/m3/verify-voice-epoch-4.md) - freezes `runner/` and `quest.toml` until the rehearsed Epoch 4 cutover completes
- [Add the nightly and release test lanes](/quest/m3/add-nightly-and-release-test-lanes.md) - runs the Cubic trough proofs nightly and before every release once they leave `gate`

## Related

- [Move heavy multi-scenario live netem matrices to async nightly and release-gate tiers](/quest/m3/tier-heavy-live-matrices-and-calibration-async.md) - tiers the live adapter suites the same way
- [Decouple A/V and Voice cache scopes and eliminate redundant pre-push runs](/quest/m3/decouple-suite-cache-scopes-and-drop-all-from-ci.md) - owns `runner/voice_test_helpers.py` extraction and cross-suite cache decoupling
- [Prune Voice Epoch 3 adapter compat branches and staged test chains](/quest/m3/prune-voice-epoch-3-compat.md) - retires Epoch 3/4 staged test duplication in `runner/test_voice*.py`
- [Fix cross-traffic accounting, sink lifecycle, and FlowObserver TCP scaling](/quest/m4/fix-cross-traffic-accounting-and-flow-observer.md) - sibling `runner/cross_traffic.py` work
