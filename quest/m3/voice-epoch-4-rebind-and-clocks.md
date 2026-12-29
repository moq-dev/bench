# [M] Voice Epoch 4: enforce shipped-only nat-rebind, per-seed blackout offsets, and harness-owned clocks

## Goal

Fix `nat-rebind` adapter asymmetry (`#248`) by deleting bespoke watchers and
scoring non-recovery honestly, eliminate TCP RTO backoff phase-locking across
seeds (`#249`), and move agent-side uplink arrival-vs-playout clock projection
into the shared Voice harness for staged Voice Epoch 4
(`profiles/voice-epoch-4/`), keeping active Voice Epoch 3 behavior unchanged
until cutover.

## Plan

Decided 2026-12-28 (maintainer, `/quest-plan` and Round 1 review):

- ✅ Enforce **strictly no adapter-authored network-change watchers** for
  `nat-rebind` (`#248`): delete bespoke netlink/interface polling loops from
  Pion, WebSocket, and MoQ Native so every row relies strictly on shipped
  stack/SDK behavior (`AGENTS.md` Rule 8), and log detection-to-recovery time
  on every row (rejected: inject a harness-owned OS `network_changed` event to
  all callers; keep current per-adapter watchers).
- ✅ **Score non-recovery as a valid result on `nat-rebind`**: when a stack
  without shipped migration stays on `10.231.0.1` after the kernel rotates
  `veth-c` to `10.231.0.3`, record `rebinds = 0` and `rebind_detected_ms = null`
  and grade the resulting lost trailing speech/WER instead of voiding the
  entire Voice matrix—updating `runner/voice/{network,impairment,contract}.py`,
  `publish/voice.py`, `site/`, and `AGENTS.md` Rule 2 while still requiring
  kernel-verified address rotation on `veth-c` (rejected: switch to a
  harness-owned OS `network_changed` signal; exclude non-migrating rows from
  `nat-rebind`).
- ✅ Deterministically offset blackout timing per seed in staged Voice Epoch 4
  (`#249`) using identical per-seed offsets across every adapter without
  multiplying matrix size: `start_ms` offsets `[0, +150, +350]` ms for uplink
  blackouts, and `after_ttfa_ms` offsets `[-150, 0, +100]` ms (350 / 500 /
  600 ms) for downlink `tts-blackout-*` so 6× TTS synthesis still leaves
  ~74% / 63% / 56% of the 8.09 s reply unsent when the blackout begins—safely
  above the `unsent_share >= 0.5` anti-bypass gate (rejected: apply `+350` ms
  to downlink `tts-blackout-*`, which leaves only ~37% unsent and voids the
  run; add a multi-length sweep; keep fixed timing).
- ✅ Move **agent-side** uplink arrival-vs-playout clock projection into the
  shared Voice runner/grader so non-device agents log raw `(sample,
  received_ms)` receipts only, while keeping receive reordering,
  `min_latency_ms` floors, WAV helpers, and every caller's downlink clock
  intact.

Implementation steps:

- **Gate Epoch 4 adapter behavior changes so active Voice Epoch 3 stays
  immutable until cutover**:
  - Pass `--epoch` (or an explicit Epoch 4 behavior flag) from
    `runner/voice/network.py` to Voice adapters so active Voice Epoch 3
    continues running with its existing watchers and agent pacing for the
    monthly cron until [Verify and cut over to Voice Epoch 4](/quest/m3/verify-voice-epoch-4.md)
    flips `active = 4` and deletes the temporary Epoch 3 compatibility
    branches.
- **Remove adapter-authored `nat-rebind` watchers and score non-recovery
  (`#248`)**:
  - For Voice Epoch 4, disable/remove the bespoke `watchAddr` / netlink
    watchers and custom address-polling reconnect loops in
    `adapters/voice-webrtc-pion/main.go`,
    `adapters/voice-websocket-tcp/caller.go`, and
    `adapters/voice-moq-native/src/caller.rs` so each transport recovers solely
    through what its stack/SDK ships.
  - Require every Voice caller adapter to report `rebind_detected_ms` (a
    monotonic timestamp when the stack detected the change, or `null` if it
    never detected/recovered).
  - Update `runner/voice/network.py`, `runner/voice/impairment.py`,
    `runner/voice/contract.py` (`_signaling`), `publish/voice.py`, `site/`, and
    `AGENTS.md` Rule 2 for Voice Epoch 4:
    - Still require kernel verification that `veth-c` rotated from
      `10.231.0.1` to `10.231.0.3` with live pre-rebind traffic and permanent
      ARP intact.
    - Allow `rebinds == 0` (and no post-rebind signaling) as a valid scored
      non-recovery when a stack fails to migrate, surfacing `rebinds` and
      detection-to-recovery time in `nat-rebind` evidence and site readouts
      instead of voiding the matrix.
- **Add deterministic per-seed blackout offsets (`#249`)**:
  - In staged `profiles/voice-epoch-4/policy.toml` and `runner/voice/matrix.py`
    (`_steps` / `VoiceCell.profile_text(seed)`):
    - Apply locked per-seed `start_ms` offsets (`[0, 150, 350]` ms) to
      uplink blackout scenarios (`blackout-*`).
    - Apply locked per-seed `after_ttfa_ms` offsets (`[-150, 0, 100]` ms,
      yielding 350 / 500 / 600 ms) to downlink blackout scenarios
      (`tts-blackout-*`) so `unsent_share >= 0.5` remains comfortably satisfied
      for 6× TTS synthesis on all three seeds.
  - Verify each seed's shifted step schedule in `runner/voice/impairment.py`
    and update `publish/voice.py` and `site/` so per-seed blackout offsets are
    rendered accurately rather than assuming one `start_ms`/`after_ttfa_ms`
    across all seeds.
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
    `adapters/voice-moq-js/evidence.py`, and the agent `audio` timestamp
    pacing in `adapters/voice-moq-native/src/media.rs`,
    `adapters/voice-websocket-tcp/media.go`, and
    `adapters/voice-webrtc-pion/playout.go`), explicitly keeping Pion's receive
    reorder/drop queue, `min_latency_ms` floor, WAV helpers, and every caller's
    `downlink_timestamps.json` clock intact.
- **Validation**:
  - Add unit and live Linux netem tests covering Voice Epoch 4 `nat-rebind`
    scored non-recovery (`rebinds == 0`, `rebind_detected_ms == null`) vs.
    migrating rows, uplink `start_ms` and downlink `after_ttfa_ms` per-seed
    offsets (including `unsent_share >= 0.5` on all 3 seeds), centralized
    agent clock equivalence with PR `#257`, Pion `min_latency_ms` floor +
    caller downlink clock preservation, and unchanged active Voice Epoch 3
    behavior.
  - Run `just check` and `just ci`.

## Required

- [Replace scattered Voice metric and epoch definitions with a single declarative registry](/quest/m3/voice-metric-registry.md) - provides the staged Voice Epoch 4 registry and `--epoch` selector

## Hosts

- linux - two-netns netem Voice tests and `nat-rebind` address rotation run on Linux

## Closes

- [moq-dev/bench#248](https://github.com/moq-dev/bench/issues/248)
- [moq-dev/bench#249](https://github.com/moq-dev/bench/issues/249)

## Related

- [Verify and cut over to Voice Epoch 4](/quest/m3/verify-voice-epoch-4.md) - rehearses and cuts over all staged Voice Epoch 4 changes together and removes temporary Epoch 3 adapter branches
- [Retire adapters/voice-moq-native into stock moq CLI and drop Cargo from flake.nix](/quest/m3/retire-voice-moq-native-crate.md) - exercises upstream shipped `Client::rebind` once available
