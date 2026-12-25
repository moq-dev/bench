# [M] Add diagnostic runner flags, typed VoiceRow, and Voice black-box blindness

## Goal

Make debugging single benchmark cells 6x–12x faster and close the Voice
anti-tamper blindfold gap by adding diagnostic-only `--seed`/`--mode`/
`--keep-failed`/`--resume` runner flags, structured schedule/contract error
context, a unified typed `VoiceRow` registry, and a black-box Voice adapter CLI
(`--call-mode` with runner-private `evidence/profile.toml`) — without changing
published epoch-1 schemas or weakening atomic publication.

## Plan

Settled 2026-12-25 (maintainer, `/quest-plan`):

- ✅ Land diagnostic CLI flags, structured error context, typed `VoiceRow`, and
  Voice black-box `--call-mode` now in this quest, keeping `PhaseSupervisor`,
  shared `moq-relay`, and A/V scenario TOML folding in a separate `m3` cleanup
  quest (rejected: drop `m3` cleanup; defer `--call-mode` until after
  `voice-moq-native` retirement).
- ✅ Add diagnostic-only `--resume` (strictly omitting `index.json`) alongside
  `--seed`/`--mode`/`--keep-failed`, and drop `--shard` (rejected: add
  `--shard k/N`; drop `--resume` too).

Implementation steps:

1. **Diagnostic-only runner flags (`runner/__main__.py`, `runner/voice/run.py`,
   `runner/bundle.py`)**:
   - Add repeatable `--seed`, `--mode` (A/V), `--keep-failed <dir>`, and
     `--resume` (reusing already-verified seed directories inside an existing
     diagnostic destination).
   - Hard-gate every diagnostic flag so `index.json` is never written when any
     filter, `--resume`, or `--keep-failed` is active, preserving `AGENTS.md`
     Rule 5's single-run all-or-nothing publication guarantee.
   - When `--keep-failed <dir>` is set and capture, verification, or grading
     fails, copy or preserve the raw `work/` directory (`host.jsonl`,
     `adapter.json`, `impairment.json`, `timestamps.json`, adapter stderr logs)
     instead of wiping it in `TemporaryDirectory` teardown.
2. **Structured schedule and contract errors**:
   - Add a `check_schedule(label, due_ms, actual_ms, limit_ms)` helper in
     `runner/netns.py` and use it in `runner/transport.py` and
     `runner/voice/impairment.py` so every off-schedule error includes exact
     `due_ms`, `actual_ms`, `delta_ms`, and `limit_ms`.
   - Include `(cell, seed, field, expected, actual)` context in validation
     errors across `runner/transport.py`, `runner/voice/contract.py`, and
     `runner/voice/impairment.py`.
3. **Unified typed `VoiceRow` registry**:
   - Replace `VOICE_ADAPTERS`, `UNBUDGETED`, `AEC_ROWS` (`runner/voice/matrix.py`),
     private `_UNCAPPED` and `_FLOOR_CAPABLE` (`runner/voice/contract.py`), and
     `executable()` (`runner/voice/run.py`) with one frozen `VoiceRow`
     dataclass mirroring A/V's `Row`. Update `publish/synthetic_voice.py` and
     tests to consume public `VoiceRow` attributes instead of private sets.
4. **Voice black-box blindness**:
   - Move Voice `work/profile.toml` into a runner-private `work/evidence/profile.toml`
     (matching A/V) and replace `--scenario <name>` in `runner/voice/network.py`
     with `--call-mode normal|cold-connect|aec` plus `--aec-params <json>` only
     on `aec`.
   - Remove `policy.toml` / `profile.toml` reads from `adapters/voice_session.py`,
     `adapters/voice-moq-js/run`, `adapters/voice-websocket-tcp/main.go`,
     `adapters/voice-moq-native/src/main.rs` (dropping
     `include_str!("../../../profiles/voice-epoch-1/policy.toml")`), and
     `runner/fixtures/voice`. Have `runner/voice/run.py` stamp `scenario` and
     `scenario_kind` into `metadata.json` itself.
5. **Verify**:
   - Update `runner/README.md` with the diagnostic flags and Voice `--call-mode`
     contract.
   - Add unit and netns tests verifying `--seed`, `--mode`, `--keep-failed`,
     `--resume` (confirming `index.json` is never emitted), `VoiceRow`, and
     black-box Voice captures.
   - Run `just check` and `just ci`.

## Hosts

- linux - two-netns runner and Voice adapter tests run on Linux

## Related

- [Unify PhaseSupervisor, moq-relay launcher, and A/V scenario definitions](/quest/m3/unify-phase-supervisor-and-av-profiles.md) - follow-on runner and profile consolidation
- [Retire adapters/voice-moq-native into stock moq CLI and drop Cargo from flake.nix](/quest/m3/retire-voice-moq-native-crate.md) - later replaces `voice-moq-native`
- [Take MoQ publish origin from the publisher's actual start instant](/quest/m0/moq-publish-origin.md) - adds frame-drift diagnostics in `adapters/moq-native/adapter.py`
