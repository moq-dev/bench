# [S] Voice Epoch 4: centralize agent-side uplink arrival and playout clocks

## Goal

Move agent-side uplink arrival-vs-playout clock projection out of the 4
non-device Voice adapters and into one shared harness implementation in
`runner/voice/presentation.py` / `grader/voice/score.py` for staged Voice
Epoch 4 (`profiles/voice-epoch-4/`), so non-device agents emit raw `(sample,
received_ms)` receipts only while active Voice Epoch 3 stays unchanged until
cutover.

## Plan

Decided 2026-12-28 (maintainer, `/quest-plan` in PR `#258`; split from
`voice-epoch-4-rebind-and-clocks.md` during `/quest-plan` parallel-unblocking
audit):

- ✅ Move **agent-side** uplink arrival-vs-playout clock projection into the
  shared Voice runner/grader so non-device agents log raw `(sample,
  received_ms)` receipts only, while keeping receive reordering,
  `min_latency_ms` floors, WAV helpers, and every caller's downlink clock
  intact.
- ✅ Split agent-clock centralization out of the former combined
  `voice-epoch-4-rebind-and-clocks.md` quest so it lands in parallel with
  `#248` (`nat-rebind`) and `#249` (blackout offsets) once
  `/quest/m3/voice-metric-registry.md` merges (rejected: keep three orthogonal
  changes serialized inside one quest).

Implementation steps:

- **Stage `profiles/voice-epoch-4/policy.toml` and `--epoch` adapter forwarding
  if not yet created by a sibling Epoch 4 quest**:
  - If `profiles/voice-epoch-4/policy.toml` and `staged = 4` (`[epochs.4]`,
    `schema_version = 21`) in `profiles/voice/epochs.toml` are not yet on
    `main`, copy `profiles/voice-epoch-3/policy.toml` with `epoch = 4` and
    register `staged = 4` (leaving `active = 3` and `profiles/voice-epoch-3/`
    untouched).
  - Ensure `runner/voice/network.py` forwards `--epoch` (or an explicit Epoch 4
    behavior flag) to Voice adapters so active Voice Epoch 3 continues running
    with its existing agent pacing until
    [Verify and cut over to Voice Epoch 4](/quest/m3/verify-voice-epoch-4.md)
    cuts over and removes temporary Epoch 3 compatibility branches.
- **Centralize agent-side uplink arrival-vs-playout clock projection**:
  - For Voice Epoch 4, have non-device agents (`voice-moq-js`,
    `voice-moq-native`, `voice-websocket-tcp`, `voice-webrtc-pion`) emit raw
    monotonic chunk receipts `(sample, received_ms)` instead of computing 1×
    real-time agent `audio` playout blocks themselves.
  - Derive both the streaming-ASR arrival clock (`uplink.speech_arrived_ms`)
    and the 1× paced clock (`uplink.end_of_turn_ms`) in one shared place
    (`runner/voice/presentation.py` / `grader/voice/score.py`), keeping browser
    rows (where Chromium only exposes played audio) equal as established in PR
    `#257`.
  - Remove **only** the agent-side 1× pacing loops (`playout()` in
    `adapters/voice-moq-js/evidence.py`, and the agent `audio` timestamp pacing
    in `adapters/voice-moq-native/src/media.rs`,
    `adapters/voice-websocket-tcp/media.go`, and
    `adapters/voice-webrtc-pion/playout.go`) for Epoch 4 (retaining Epoch 3
    compatibility until cutover), explicitly keeping Pion's receive
    reorder/drop queue, `min_latency_ms` floor, WAV helpers, and every caller's
    `downlink_timestamps.json` clock intact.
- **Validation**:
  - Add unit and live Linux netem tests proving centralized agent clock
    projection matches PR `#257` identically, Pion's `min_latency_ms` floor and
    caller downlink clocks remain intact, and active Voice Epoch 3 behavior is
    unchanged.
  - Run `just check` and `just ci`.

## Required

- [Replace scattered Voice metric and epoch definitions with a single declarative registry](/quest/m3/voice-metric-registry.md) - provides the staged Voice Epoch 4 registry and `--epoch` selector

## Hosts

- linux - two-netns netem Voice adapter and clock projection tests run on Linux

## Related

- [Verify and cut over to Voice Epoch 4](/quest/m3/verify-voice-epoch-4.md) - rehearses and cuts over all staged Voice Epoch 4 changes together and removes temporary Epoch 3 adapter branches
- [Voice Epoch 4: enforce shipped-only nat-rebind and score non-recovery](/quest/m3/voice-epoch-4-nat-rebind.md) - sibling Voice Epoch 4 quest
- [Voice Epoch 4: add deterministic per-seed blackout offsets](/quest/m3/voice-epoch-4-blackout-offsets.md) - sibling Voice Epoch 4 quest
