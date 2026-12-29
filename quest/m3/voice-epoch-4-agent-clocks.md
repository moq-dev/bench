# [S] Voice Epoch 4: shared harness agent clocks, speech_arrived_ms fix, and Clean sweep gate

## Goal

Move Epoch 4 agent-side uplink receipt-to-arrival/playout clock projection into
the shared Voice harness (retiring Epoch 4 agent 1× pacing loops in non-browser
adapters), fix the 10–20 ms `speech_arrived_ms` intra-chunk / Opus-lookahead
straddle bias in `grader/voice/score.py` for Epoch 4+, and re-gate all
`kind == "clean"` Voice cells (including `clean-max-100` and `clean-max-5000`)
under objective Clean integrity gates (`AGENTS.md` Rule 4) without altering
active Voice Epoch 3.

## Plan

Decided 2026-12-29 (maintainer, `/quest-plan` 24-hour PR audit):

- ✅ Split shared harness agent clocks out of reverted PR `#278` and bundle two
  formula/gate fixes into staged Voice Epoch 4 (`epoch >= 4`) so Epoch 4 is a
  complete, long-lived Voice methodology reset:
  1. Fix `grader/voice/score.py:381` (`speech_arrived_ms`) so both playout time
     and arrival time are measured from the start of the chunk containing the
     end of the last matched 10 ms step (`last_end = min(position + audio.STEP
     - 1, len(received) - 1)`, `chunk_start` = start sample of that chunk,
     `queue_wait_ms = max(0.0, clock[chunk_start] - received[chunk_start])`,
     `speech_arrived_ms = float(latency[last] - queue_wait_ms)`). Measuring
     both from the same chunk start eliminates the 10–20 ms intra-chunk /
     Opus-lookahead discount on non-browser rows vs Chrome/LiveKit (matching
     `grader/README.md:236`) while clamping `queue_wait_ms >= 0` guarantees
     `speech_arrived_ms <= end_of_turn_ms` (`grader/voice/report.py:62-64`)
     even when a 10 ms step straddles two 20 ms chunks.
  2. Re-gate all `kind == "clean"` Voice cells (`clean`, `clean-max-100`,
     `clean-max-5000`) under objective Clean capture integrity gates in Epoch 4+
     (reversing PR `#253`'s `cell.profile == "clean"` exemption, because 100 ms
     has 99 ms of headroom on a 1 ms clean link and failing it indicates a real
     transport/budget bug) (rejected: keep swept `clean-max-*` cells
     observational-only).

Implementation steps:

- **Unify Epoch 4 receipt-to-playout clock projection in one helper**:
  - Implement a single pure projection helper in `grader/voice/clock.py` (or
    `grader/voice/score.py` shared with `runner/voice/presentation.py`) that
    takes agent-reported `received` chunk timestamps plus `min_latency_ms` (read
    consistently from `manifest["agent"]["min_latency_ms"]`, never the caller's
    top-level field) and produces both `arrival_clock` and real-time playout
    `heard_ms` using consistent floor semantics (`max(first_at + floor, p0_at)`,
    matching Pion's existing `playout.go` contract).
  - Avoid duplicating validation/re-reading `timestamps.json` between
    `_receipt_clocks` and `_received`.
  - Gate on `epoch >= 4` so active Epoch 3 (`schema_version == 20`) keeps its
    exact published `"audio"` + `"received"` contract and `speech_arrived_ms`
    formula (`AGENTS.md` Rule 6).
- **Retire Epoch 4 agent 1× pacing loops in non-browser adapters**:
  - Using the canonical `--epoch` flag preserved by
    `revert-voice-epoch-4-rebind-and-clocks.md`, on `--epoch 4` non-browser
    Voice agents (`voice-moq-js`, `voice-moq-native`, `voice-websocket-tcp`,
    `voice-webrtc-pion`) emit raw ordered `received` receipts without running
    bespoke 1× playout-clock loops (preserving Pion's RTP receive reordering,
    latency-floor reporting, WAV helpers, and caller downlink clocks; keeping
    Epoch 3 paths intact until post-cutover cleanup).
  - Update `runner/voice/presentation.py` and `runner/voice/contract.py` to
    require receipt-only uplink timestamps for non-browser agents on `epoch >= 4`
    while still rejecting `received` on `VoiceRow.browser_agent` rows.
- **Fix `speech_arrived_ms` chunk-end straddle bias for Epoch 4+**:
  - For `epoch >= 4` (`schema_version >= 21`), locate the chunk containing
    `last_end = min(position + audio.STEP - 1, len(received) - 1)` (using the
    chunk's start sample `chunk_start`), compute `queue_wait_ms = max(0.0,
    clock[chunk_start] - received[chunk_start])`, and set
    `speech_arrived_ms = float(latency[last] - queue_wait_ms)`. On-time zero-
    backlog speech scores `speech_arrived_ms == end_of_turn_ms` regardless of
    where `last` falls inside or across 20 ms chunks, and `speech_arrived_ms`
    can never exceed `end_of_turn_ms`.
  - Keep Epoch 3's exact formula (`grader/voice/score.py:381`) when grading
    Epoch 3 fixtures/runs.
- **Re-gate all `kind == "clean"` Voice cells on Epoch 4+**:
  - In `runner/voice/run.py`, `runner/voice/bundle.py`, and `publish/voice.py`,
    apply `clean(report)` to every cell whose scenario has `kind == "clean"`
    when `epoch >= 4` (while preserving `cell.profile == "clean"` for retained
    Epochs 2–3 runs so published historical runs stay readable).
  - Ensure diagnostic and full runs measure and gate all selected Clean cells
    before impaired cells begin.
- **Validation**:
  - Add unit tests in `grader/test_voice.py`, `runner/test_voice.py`, and
    `publish/test_publish.py` covering:
    - On-time zero-backlog speech scoring `speech_arrived_ms == end_of_turn_ms`
      even when `last` straddles chunk boundaries under Epoch 4, while Epoch 3
      keeps its locked behavior.
    - Burst-delayed speech scoring `speech_arrived_ms < end_of_turn_ms` with
      consistent `agent.min_latency_ms` floor handling.
    - `clean-max-100` / `clean-max-5000` failing the Clean gate on degraded
      Epoch 4 captures while passing on healthy ones.
  - Run live Voice adapter tests under `--epoch 4` and full `just check` /
    `just ci` on Linux.

## Required

- [Revert PR #278 to restore clean Voice Epoch 3 and unblock Epoch 4](/quest/m3/revert-voice-epoch-4-rebind-and-clocks.md) - reverts `#278`'s incomplete shared-clock changes first

## Hosts

- linux - Voice grader, runner, and adapter tests run on Linux

## Related

- [Verify and cut over to Voice Epoch 4](/quest/m3/verify-voice-epoch-4.md) - rehearses and cuts over staged Voice Epoch 4
