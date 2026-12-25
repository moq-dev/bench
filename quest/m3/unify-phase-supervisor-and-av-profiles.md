# [M] Unify PhaseSupervisor, moq-relay launcher, and A/V scenario definitions

## Goal

Deduplicate the A/V and Voice netns phase supervisors into one shared
`PhaseSupervisor`, consolidate `moq-relay` startup/ready/metrics handling into
one shared helper, and fold A/V scenario definitions into
`profiles/epoch-1/policy.toml` (deriving `GROUPS` dynamically) so adding a new
scenario takes one declarative table entry without altering emitted
`profile.toml` bytes, `runner/fixtures/tc.json`, or published epoch-1 schemas.

## Plan

Settled 2026-12-25 (maintainer, `/quest-plan`):

- ✅ Split `PhaseSupervisor`, shared `moq-relay` helper, and A/V scenario TOML
  folding into this separate `m3` cleanup quest (rejected: bundle with immediate
  diagnostic/blindness work; drop cleanup).

Implementation steps:

1. **Shared `PhaseSupervisor` (`runner/netns.py`, `runner/transport.py`,
   `runner/voice/network.py`)**:
   - Extract the common two-namespace lifecycle state machine (setup, role
     launch, anchor acquisition, ordered timed phase transitions, drain
     deadlines, and teardown) into a typed `PhaseSupervisor` in
     `runner/netns.py`.
   - Migrate `runner/transport.py` and `runner/voice/network.py` onto it while
     keeping `impairment.report.json` and `backend.json` schemas and checks
     byte-for-byte compatible.
2. **Shared `moq-relay` launcher helper**:
   - Extract one `adapters/moq_relay.py` helper encapsulating `moq-relay` spawn,
     `listening addr=...` port discovery, `/certificate.sha256` pinning, and
     `/metrics` egress reads, replacing the duplicated implementations in
     `adapters/moq-native/adapter.py`, `adapters/moq-js-relay/run`, and
     `adapters/voice-moq-js/run`.
3. **Single-table A/V scenario declaration**:
   - Fold the 10 scenario TOMLs under `profiles/epoch-1/<group>/<name>.toml`
     into `[scenarios.<name>]` in `profiles/epoch-1/policy.toml` (matching
     `profiles/voice-epoch-1/policy.toml` from
     [moq-dev/bench#165](https://github.com/moq-dev/bench/pull/165)) and derive
     `GROUPS` in `runner/matrix.py` from `policy.toml`, preserving the exact
     emitted `profile.toml` contents (including `clean`'s `name = "near-zero"`
     for epoch-1 compatibility) and `runner/fixtures/tc.json`.
   - Replace hardcoded cell-count magic numbers in `runner/test_runner.py` with
     assertions derived from `ROWS` and `GROUPS`.
4. **Verify**:
   - Confirm `runner/fixtures/tc.json` and all epoch-1 emitted `profile.toml`
     bytes match unchanged.
   - Run `just check` and `just ci`.

## Hosts

- linux - two-netns runner and adapter tests run on Linux

## Related

- [Add diagnostic runner flags, typed VoiceRow, and Voice black-box blindness](/quest/m0/harness-diagnostics-and-voice-blindness.md) - pairs with this cleanup on the ergonomics side
- [Eliminate supervisor fork stalls and adapter timing/port races](/quest/m0/deterministic-supervisors-and-adapter-races.md) - hardens the supervisor primitives before or alongside unification
- [Retire adapters/voice-moq-native into stock moq CLI and drop Cargo from flake.nix](/quest/m3/retire-voice-moq-native-crate.md) - further consolidates native MoQ adapters onto `adapters/moq-native/`
