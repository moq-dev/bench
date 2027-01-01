# [S] Prune Voice Epoch 3 adapter compat branches and staged test chains

## Goal

After Voice Epoch 4 cuts over and its post-merge default rehearsal is green,
delete all temporary Epoch 3 execution compatibility branches across the six
Voice adapters, `runner/voice/`, and `grader/voice/`, and remove all
`BENCH_VOICE_EPOCH=4 ... -kStagedRebind` chains from `quest.toml` (while
keeping the epoch-generic `[tests.voice-staged-live]` suite for future staged
epochs and keeping published `profiles/voice-epoch-1/` and
`profiles/voice-epoch-3/` policies, `profiles/LOCK.json`, and historical
site/report readers strictly immutable per `AGENTS.md` Rule 6).

## Plan

Decided 2026-12-31 (maintainer, `/quest-plan` from 2026-12-31 UTC 24h PR audit):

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
- **Delete Epoch 3 execution branches across adapters, runner, and grader**
  (`AGENTS.md` Rule 8):
  - Audit all `epoch < 4`, `epoch >= 4`, `epoch <= 3`, `OUTAGE_EPOCH`, and
    `outageEpoch` references across `adapters/`, `runner/`, `grader/`, and
    `publish/` so no dead pre-Epoch-4 execution branch survives.
  - `adapters/voice_session.py`: drop the pre-Epoch-4 `--epoch` default (`3`)
    and Epoch 3 branch handling (`:15`, `:31`).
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
  - `runner/voice/{network.py,contract.py,matrix.py}`, `runner/fixtures/voice`,
    `grader/voice/{clock.py,score.py}`, and `publish/synthetic_voice.py`:
    remove pre-Epoch-4 live execution/generation branches (`network.py:227`,
    `contract.py:215,320,397`, `matrix.py:161`, `fixtures/voice:237`,
    `clock.py:109`, `score.py:70`, `synthetic_voice.py:114`) while keeping
    historical published-run readers for Epochs 1 and 3 intact.
- **Clean up `StagedRebind` test splits and `quest.toml`**:
  - Remove `epoch < 4` branches in `runner/test_voice_netem.py` and
    `grader/test_voice.py` where they only exist to keep active Epoch 3 passing
    alongside staged Epoch 4.
  - Fold `StagedRebind` test subclasses across `adapters/voice_live.py`,
    `adapters/voice-*/test_*.py`, `runner/test_voice*.py`,
    `grader/test_voice.py`, and `publish/test_publish.py` into the normal
    active-epoch test classes (removing the `-kStagedRebind` split).
  - Remove all `&& BENCH_VOICE_EPOCH=4 ... -kStagedRebind` command chains from
    `quest.toml` (including `[tests.publish]`).
  - **Keep** `[tests.voice-staged-live]` and `adapters/test_voice_staged.py`
    (which already skips cleanly via `registry.STAGED is None`), replacing the
    hardcoded `BENCH_VOICE_EPOCH=4` prefix in `quest.toml` with dynamic
    staged-epoch selection (selecting `registry.STAGED` when set, otherwise
    running with no override so `unittest.skipIf` skips cleanly) so Voice
    Epoch 5 gets live staged coverage automatically.
- **Clean up temporary `AGENTS.md` Epoch 3 vs. 4 caveats**:
  - Remove the temporary Voice Epoch 3 clauses from `AGENTS.md` Rule 2
    (`Voice Epoch 3 requires ...`) and Rule 4 (`(Voice Epoch 3 gates
    cell.profile == "clean" only)`).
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
