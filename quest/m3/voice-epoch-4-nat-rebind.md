# [M] Voice Epoch 4: enforce shipped-only nat-rebind and score non-recovery

## Goal

Fix `nat-rebind` adapter asymmetry (`#248`) in staged Voice Epoch 4
(`profiles/voice-epoch-4/`) by deleting bespoke caller network-change watchers,
adding a uniform post-utterance recovery timeout and `rebind_detected_ms`
telemetry across all Voice caller adapters, and scoring non-recovery
(`rebinds == 0`) honestly instead of voiding the Voice matrix—keeping active
Voice Epoch 3 unchanged until cutover.

## Plan

Decided 2026-12-28 (maintainer, `/quest-plan` in PR `#258`; split from
`voice-epoch-4-rebind-and-clocks.md` during `/quest-plan` parallel-unblocking
audit):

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
- ✅ Split `#248` (`nat-rebind`) from `#249` (blackout offsets) and agent-clock
  centralization so all three run in parallel once
  `/quest/m3/voice-metric-registry.md` merges (rejected: keep three orthogonal
  changes bundled in one quest).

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
    with its existing watchers for the monthly cron until
    [Verify and cut over to Voice Epoch 4](/quest/m3/verify-voice-epoch-4.md)
    cuts over and removes temporary Epoch 3 compatibility branches.
- **Remove adapter-authored `nat-rebind` watchers and score non-recovery
  (`#248`)**:
  - For Voice Epoch 4, disable/remove the bespoke `watchAddr` / netlink
    watchers and custom address-polling reconnect loops in
    `adapters/voice-webrtc-pion/main.go`,
    `adapters/voice-websocket-tcp/caller.go`, and
    `adapters/voice-moq-native/src/caller.rs` so each transport recovers solely
    through what its stack/SDK ships.
  - Define one **uniform post-utterance recovery timeout** on `nat-rebind`
    (identical across every adapter, bounded well inside `runner/netns.py`'s
    `caller_budget_ms`): if the path has not recovered by the end of that
    window, both caller and agent exit cleanly (zero exit code) and flush the
    audio and manifests they captured instead of hanging in `hear()` / `/reply`
    until `runner/netns.py` aborts the capture.
  - Require every Voice caller adapter to report `rebind_detected_ms` (a
    monotonic timestamp when the stack detected the change, or `null` if it
    never detected/recovered).
  - Always record the kernel's `rebind_ms` in `runner/voice/network.py`
    whenever the `nat-rebind` rotation phase ran (even when `rebinds == 0`), so
    `runner/voice/run.py` and the grader always evaluate `rebind_words_lost` /
    `rebind_wer` at the true kernel rotation instant.
  - Update `runner/voice/network.py`, `runner/voice/impairment.py`,
    `runner/voice/contract.py`, `runner/voice/presentation.py`,
    `grader/voice/score.py`, `publish/voice.py`, `site/`, `runner/README.md`,
    and `AGENTS.md` Rule 2 for Voice Epoch 4:
    - Still require kernel verification that `veth-c` rotated from
      `10.231.0.1` to `10.231.0.3` with live pre-rebind traffic and permanent
      ARP intact.
    - When `rebinds == 0` on `nat-rebind` (stack never migrated):
      - `merge_roles` and `verify_adapter`: allow `encoded_bytes.down == 0`
        (still requiring `encoded_bytes.up > 0` from pre-rebind speech) and
        skip post-rebind `_signaling` enforcement.
      - `verify_synthesis`: allow empty `tts_handoff_ms` when no reply was
        triggered on a dead path.
      - `runner/voice/presentation.py`: allow an empty `downlink.wav` / empty
        `tts_handoff_ms` without indexing `tts_handoff_ms[0]`.
      - `grader/voice/score.py`: allow an empty `downlink.wav` on non-recovered
        `nat-rebind` and emit paired complete-outage downlink metrics
        (`speech_coverage_pct = 0`, `audio_coverage_pct = 0`,
        `silence_pct = 100`, `underruns = 0`, `null` for `ttfa_ms` /
        `latency_ms` / `visqol_mos` / `dnsmos_*`) so `AGENTS.md` Rule 6 holds.
    - Surface `rebinds` and `rebind_detected_ms` (including `0` / `null`
      non-recovery) in `nat-rebind` evidence and site readouts, and update
      `runner/README.md` to drop the requirement that the caller always
      recovers before the agent replies.
- **Validation**:
  - Add unit and live Linux netem tests covering Voice Epoch 4 `nat-rebind`
    scored non-recovery (`rebinds == 0`, `rebind_detected_ms == null`) vs.
    migrating rows, and unchanged active Voice Epoch 3 behavior.
  - Run `just check` and `just ci`.

## Required

- [Replace scattered Voice metric and epoch definitions with a single declarative registry](/quest/m3/voice-metric-registry.md) - provides the staged Voice Epoch 4 registry and `--epoch` selector

## Hosts

- linux - two-netns netem Voice tests and `nat-rebind` address rotation run on Linux

## Closes

- [moq-dev/bench#248](https://github.com/moq-dev/bench/issues/248)

## Related

- [Verify and cut over to Voice Epoch 4](/quest/m3/verify-voice-epoch-4.md) - rehearses and cuts over all staged Voice Epoch 4 changes together and removes temporary Epoch 3 adapter branches
- [Voice Epoch 4: add deterministic per-seed blackout offsets](/quest/m3/voice-epoch-4-blackout-offsets.md) - sibling Voice Epoch 4 quest
- [Voice Epoch 4: centralize agent-side uplink arrival and playout clocks](/quest/m3/voice-epoch-4-agent-clocks.md) - sibling Voice Epoch 4 quest
- [Retire adapters/voice-moq-native into stock moq CLI and drop Cargo from flake.nix](/quest/m3/retire-voice-moq-native-crate.md) - exercises upstream shipped `Client::rebind` once available
