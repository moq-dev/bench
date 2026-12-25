# [M] Add diagnostic runner flags, typed VoiceRow, and Voice black-box blindness

## Goal

Make debugging single benchmark cells 6x–12x faster and close the Voice
anti-tamper blindfold gap by adding diagnostic-only `--suite`/`--seed`/`--mode`/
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
- ✅ Remove `voice-webrtc-chrome`'s `rebind` scenario-kind gate by keeping
  Chromium's own `pc.connectionState` (`disconnected`/`failed`) trigger for
  background ICE restart across all scenarios (delegated maintainer decision
  during `/quest-plan` review), preserving today's `nat-rebind` timing and
  keeping the adapter thin on browser-native signals (rejected: wait for
  `failed` only, which delays recovery past the call window; add an external
  netlink address watcher in `session.mjs`).

Implementation steps:

1. **Diagnostic-only runner flags (`runner/__main__.py`, `runner/voice/run.py`,
   `runner/bundle.py`)**:
   - Add `--suite` (A/V group filter in `GROUPS`), repeatable `--seed`,
     `--mode` (A/V), boolean `--keep-failed`, and `--resume` (reusing
     already-verified seed directories inside an existing diagnostic
     destination).
   - Hard-gate every diagnostic flag so `index.json` is never written when any
     filter, `--resume`, or `--keep-failed` is active, preserving `AGENTS.md`
     Rule 5's single-run all-or-nothing publication guarantee.
   - Keep `staged()` atomic (`TemporaryDirectory` + rename on success, refusing
     existing output) for full publishable runs. For diagnostic runs, write
     each verified seed directory directly into the destination (creating it if
     absent, allowing an existing diagnostic destination without `index.json`
     when `--resume` is passed, and refusing `--resume` if `index.json` exists
     so published bundles are never mutated) so verified seeds survive a later
     seed failure; `--resume` skips only seeds whose on-disk evidence passes
     `fingerprint()` + verification.
   - When `--keep-failed` is set and capture, verification, or grading fails,
     preserve the failing `work/` directory beside `output` with a `.failed`
     suffix (`host.jsonl`, `adapter.json`, `impairment.json`,
     `timestamps.json`, adapter stderr logs) instead of wiping it in
     `TemporaryDirectory` teardown.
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
   - First update `adapters/voice-webrtc-chrome/session.mjs` and
     `adapters/voice-webrtc-chrome/peer.js` to drop the `rebind` scenario-kind
     gate so Chrome handles NAT rebinds blindly without scenario knowledge
     (matching the other Voice rows): always arm the agent's `follow()`
     listener for `restart-offer` (stopping cleanly on `finish`), remove the
     `pc.connectionState === 'failed' && !rebind` fatal error gate, and run the
     caller's ICE-restart `recover()` reactively in the background whenever
     Chromium reports `disconnected` or `failed` (preserving today's
     `nat-rebind` trigger and recovery timing without blocking normal calls
     when no disconnect occurs). Update `adapters/voice-webrtc-chrome/README.md`
     to match.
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
   - Add unit and netns tests verifying `--suite`, `--seed`, `--mode`,
     `--keep-failed`, `--resume` after a mid-run seed failure (confirming
     verified seeds are reused, `index.json` is never emitted, and `--resume`
     refuses a directory containing `index.json`), `VoiceRow`, and black-box
     Voice captures (including `webrtc-chrome-tuned` `nat-rebind` and blackout
     scenarios under `--call-mode normal`).
   - Run `just check` and `just ci`.

## Hosts

- linux - two-netns runner and Voice adapter tests run on Linux

## Related

- [Add one-command repro CLI, preflight doctor, and quest-free just recipes](/quest/m1/one-command-repro-and-doctor.md) - builds `just` recipes and repro docs on top of these diagnostic flags
- [Unify PhaseSupervisor, moq-relay launcher, and A/V scenario definitions](/quest/m3/unify-phase-supervisor-and-av-profiles.md) - follow-on runner and profile consolidation
- [Retire adapters/voice-moq-native into stock moq CLI and drop Cargo from flake.nix](/quest/m3/retire-voice-moq-native-crate.md) - later replaces `voice-moq-native`
- [Take MoQ publish origin from the publisher's actual start instant](/quest/m0/moq-publish-origin.md) - adds frame-drift diagnostics in `adapters/moq-native/adapter.py`
