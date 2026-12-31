# [S] Prune Voice Epoch 3 adapter compat branches and staged test chains

## Goal

After Voice Epoch 4 cuts over and its post-merge default rehearsal is green,
delete all temporary Epoch 3 adapter compatibility branches across the six
Voice adapters and `runner/voice/`, and remove the nine
`BENCH_VOICE_EPOCH=4 ... -kStagedRebind` chains and `[tests.voice-staged-live]`
from `quest.toml`, while keeping published `profiles/voice-epoch-1/` and
`profiles/voice-epoch-3/` policies, `profiles/LOCK.json`, and historical
site/report readers strictly immutable (`AGENTS.md` Rule 6).

## Plan

Decided 2026-12-30 (maintainer, `/quest-plan` from 2026-12-31 24h PR audit):

- ✅ Track the Epoch 3 compatibility-branch and `quest.toml` `-kStagedRebind`
  cleanup explicitly as a post-cutover quest gated on
  `/quest/m3/verify-voice-epoch-4.md` so temporary compat layers and staged test
  suffixes are deleted promptly after cutover (per `AGENTS.md` pruning rules
  and `verify-voice-epoch-4.md`'s follow-up plan).

Implementation steps:

- **Confirm post-cutover prerequisite**:
  - Verify `profiles/voice/epochs.toml` has `active = 4` (with `staged`
    removed) and the post-cutover default `rehearse voice` workflow on `main`
    has passed before deleting Epoch 3 execution paths.
- **Delete Epoch 3 execution branches in Voice adapters** (`AGENTS.md` Rule 8):
  - `adapters/voice-moq-js/{agent.ts,caller.mjs,page.js,run}`: remove
    `epoch < 4` / `epoch >= 4` forks (legacy browser-baseline echo label,
    pre-Epoch-4 non-room AEC path, pre-Epoch-4 playout recording, and
    pre-Epoch-4 timeout bypass).
  - `adapters/voice-moq-native/src/{main.rs,caller.rs,agent.rs}`: remove
    `OUTAGE_EPOCH` / `epoch < 4` forks and the legacy Epoch 3 manual
    `Client::rebind` reconnect branch so the adapter only runs the Epoch 4+
    shipped-stack path.
  - `adapters/voice-webrtc-chrome/{manifest.py,peer.js,session.mjs}` and
    `adapters/voice-webrtc-livekit/{page.mjs,session.mjs}`: remove `epoch >= 4`
    conditionals and always emit Epoch 4+ outage/disconnect telemetry.
  - `adapters/voice-webrtc-pion/{main.go,playout.go}`: remove `outageEpoch` /
    `Epoch < 4` conditionals, `receiptsOnly` toggle, and the Epoch 3 manual
    netlink ICE-restart workaround.
  - `adapters/voice-websocket-tcp/{main.go,caller.go,agent.go,media.go,outage.go,outage_test.go}`:
    remove `outageEpoch` / `epoch < 4` conditionals, `receiptsOnly` toggle,
    the Epoch 3 manual netlink reconnect loop, and `TestNobodyGivesUpBeforeEpoch4`.
- **Clean up `runner/voice/`, `runner/fixtures/voice`, and tests**:
  - Remove `epoch < 4` execution checks in `runner/voice/network.py` (line 227)
    and `runner/fixtures/voice` (line 237), plus `epoch < 4` branches in
    `runner/test_voice_netem.py` and `grader/test_voice.py` where they only
    exist to keep active Epoch 3 passing alongside staged Epoch 4.
  - Fold `StagedRebind` test subclasses across `adapters/voice_live.py`,
    `adapters/voice-*/test_*.py`, `runner/test_voice*.py`,
    `grader/test_voice.py`, and `publish/test_publish.py` into the normal
    active-epoch test classes (removing the `-kStagedRebind` split).
  - Remove all nine `&& BENCH_VOICE_EPOCH=4 ... -kStagedRebind` command chains
    and `[tests.voice-staged-live]` (and `adapters/test_voice_staged.py` once
    folded into regular live tests) from `quest.toml`.
- **Preserve published Epoch 1 & 3 immutability** (`AGENTS.md` Rule 6):
  - Do **not** touch `profiles/voice-epoch-1/`, `profiles/voice-epoch-3/`, or
    their SHA-256 locks in `profiles/LOCK.json`.
  - Keep `publish/` and `site/` historical readers for Voice Epochs 1 and 3
    (schemas `1..20`) intact and covered by compatibility tests.
- Run `just check` and `just ci`.

## Required

- [Verify and cut over to Voice Epoch 4](/quest/m3/verify-voice-epoch-4.md) - Epoch 3 execution paths stay in place until active = 4 cuts over and its default rehearsal is green

## Hosts

- linux - live two-netns netem Voice adapter tests run on Linux

## Related

- [Stage Voice Epoch 5 competing-TCP bufferbloat scenarios](/quest/m5/voice-epoch-5-bufferbloat.md) - cleaner Epoch 4+ baseline before staging Epoch 5
