# [M] Voice Epoch 4: enforce shipped-only nat-rebind, per-seed blackout offsets, and harness-owned clocks

## Goal

Fix `nat-rebind` adapter asymmetry (`#248`), eliminate TCP RTO backoff
phase-locking across seeds (`#249`), and move uplink arrival-vs-playout clock
projection out of individual adapters into the shared Voice harness for staged
Voice Epoch 4 (`profiles/voice-epoch-4/`).

## Plan

Decided 2026-12-28 (maintainer, `/quest-plan`):

- ✅ Enforce **strictly no adapter-authored network-change watchers** for
  `nat-rebind` (`#248`): delete bespoke netlink/interface polling loops from
  Pion, WebSocket, and MoQ Native so every row relies strictly on shipped
  stack/SDK behavior (`AGENTS.md` Rule 8), and log detection-to-recovery time
  on every row (rejected: inject a harness-owned OS `network_changed` event to
  all callers; keep current per-adapter watchers).
- ✅ Deterministically offset blackout `start_ms` per seed in staged Voice
  Epoch 4 (`#249`) using identical per-seed offsets across every adapter (e.g.,
  `0`, `+150`, `+350` ms) so 3 seeds sample across TCP RTO / QUIC PTO phases
  without multiplying matrix size (rejected: add a multi-length dropout sweep;
  keep fixed `start_ms` and only log `TCP_INFO`).
- ✅ Move arrival-vs-playout clock derivation into the shared Voice runner/grader
  so non-device adapters log raw chunk arrival timestamps only, deleting
  duplicated 1× real-time `playout()` pacing loops across four languages.

Implementation steps:

- **Remove adapter-authored `nat-rebind` watchers (`#248`)**:
  - Delete `watchAddr` / netlink watchers and custom address-polling reconnect
    loops from `adapters/voice-webrtc-pion/main.go`,
    `adapters/voice-websocket-tcp/caller.go`, and
    `adapters/voice-moq-native/src/caller.rs` so each transport recovers solely
    through what its stack/SDK ships. (If upstream `moq` CLI gains built-in
    interface-change `Client::rebind`, `retire-voice-moq-native-crate.md` will
    exercise that shipped behavior directly.)
  - Require every Voice caller adapter to log its stack-observed rebind
    detection timestamp (e.g., `rebind_detected_ms` in `caller.events.jsonl` or
    `adapter.json`) and surface detection-to-recovery time in `nat-rebind`
    evidence.
- **Add deterministic per-seed blackout `start_ms` offsets (`#249`)**:
  - Extend `profiles/voice-epoch-4/policy.toml` and `runner/voice/matrix.py`
    (`_steps` / `VoiceCell.profile_text(seed)`) so blackout scenarios apply a
    locked per-seed `start_ms` offset (e.g. `seed_start_offsets_ms = [0, 150, 350]`,
    identical for every row on seed `s`), keeping `blackout_ms` unchanged and
    verifying every seed's shifted step schedule in `runner/voice/impairment.py`.
  - Confirm `publish/voice.py` and `site/` display per-seed schedules honestly
    without assuming identical `start_ms` across all three seeds.
- **Centralize uplink arrival-vs-playout clock projection**:
  - Have non-device agents (`voice-moq-js`, `voice-moq-native`,
    `voice-websocket-tcp`, `voice-webrtc-pion`) emit raw monotonic chunk
    receipts `(sample, received_ms)` instead of pre-computing 1× real-time
    `playout()` clocks in Go, Rust, and Python.
  - Derive both the streaming-ASR arrival clock (`uplink.speech_arrived_ms`)
    and the 1× paced clock (`uplink.end_of_turn_ms`) in one place
    (`runner/voice/presentation.py` / `grader/voice/score.py`), keeping
    browser rows (where Chromium only exposes played audio) explicitly marked
    equal as established in PR `#257`.
  - Delete the duplicated `playout()` implementations from
    `adapters/voice-moq-js/evidence.py`, `adapters/voice-moq-native/src/media.rs`,
    `adapters/voice-websocket-tcp/media.go`, and
    `adapters/voice-webrtc-pion/playout.go`.
- **Validation**:
  - Add unit and live Linux netem tests verifying per-seed blackout offsets,
    detection-time logging across `nat-rebind` rows, and equivalence between
    the centralized arrival/playout projection and PR `#257`'s formulas.
  - Run `just check` and `just ci`.

## Required

- [Replace scattered Voice metric and epoch definitions with a single declarative registry](/quest/m3/voice-metric-registry.md) - provides the staged Voice Epoch 4 registry and `--epoch` selector

## Hosts

- linux - two-netns netem Voice tests and `nat-rebind` address rotation run on Linux

## Closes

- [moq-dev/bench#248](https://github.com/moq-dev/bench/issues/248)
- [moq-dev/bench#249](https://github.com/moq-dev/bench/issues/249)

## Related

- [Verify and cut over to Voice Epoch 4](/quest/m3/verify-voice-epoch-4.md) - rehearses and cuts over all staged Voice Epoch 4 changes together
- [Retire adapters/voice-moq-native into stock moq CLI and drop Cargo from flake.nix](/quest/m3/retire-voice-moq-native-crate.md) - exercises upstream shipped `Client::rebind` once available
