# [M] Migrate voice-moq-native sessions with Client::rebind

## Goal

Both native MoQ Voice rows (`moq-native-direct` and `moq-native-relay`) keep
one QUIC session across `nat-rebind` through `moq_tokio::Client::rebind`, with
the agent still observing both caller addresses, and no change to profiles,
formulas, or the rebind check.

## Plan

Settled via `/quest-import` triage of
[moq-dev/bench#172](https://github.com/moq-dev/bench/issues/172):

- Triage: Plan — adopt `moq-tokio`'s `Client::rebind`
  ([moq-dev/moq#14005](https://github.com/moq-dev/moq/pull/14005)) in
  `voice-moq-native` once upstream also exposes live post-migration remote
  addresses on server sessions and `moq-relay` `/sessions`, keeping the
  anti-tamper agent-side `peer_history` check unchanged (alternatives: trust
  caller `observed_address()`, which weakens anti-tamper; fold into crate
  retirement; close and document redial).
- Maintainer: ✅ Keep agent-side `peer_history` proof unchanged and wait on an
  upstream `moq-dev/moq` API exposing the live remote address after QUIC
  connection migration (rejected: trust caller-reported `observed_address()`).
- Maintainer: ✅ Do not block the first Voice publication (2027-01-05) on
  `Client::rebind` — link `quest/m2/voice-site-and-schedule.md` under
  `## Related` (not `## Required`); epoch 1 locks profiles/formulas rather than
  adapter behavior, and if this misses the first run the site notes that
  `voice-moq-native` redials (rejected: hold launch on upstream migration
  observability).

Implementation steps:

1. **Bump the `moq` pin together** across `flake.lock`, the six `moq` git
   dependencies in `adapters/voice-moq-native/Cargo.toml`, and
   `adapters/voice-moq-native/Cargo.lock` to a commit carrying both
   `moq_tokio::Client::rebind`
   ([moq-dev/moq#14005](https://github.com/moq-dev/moq/pull/14005)) and
   [moq-dev/moq#14046](https://github.com/moq-dev/moq/issues/14046), keeping
   `cargo_and_flake_pin_one_moq` (`adapters/voice-moq-native/src/main.rs:182`)
   passing.
2. **Migrate instead of redialing in `adapters/voice-moq-native/src/caller.rs`**:
   retain and return `moq_tokio::Client` from `dial` (`:23`) alongside
   `moq_tokio::Connection`, and update `connected` (`:64`) so an interface
   address change (`:87`) calls `client.rebind((rotated, 0).into())` instead of
   dialing a replacement connection. Keep `connects == 1` (`:186`) while
   `hop.local` (`:159`) still reports the post-migration `observed_address()`.
3. **Record in-session address changes in `adapters/voice-moq-native/src/agent.rs`**:
   update `Peers::saw` (`:21`) so it records distinct peer addresses observed
   within a single live session rather than one address per session ID. Direct
   mode (`listen`, `:215`) reads live post-migration remote address updates
   from the accepted `moq-tokio` session, and relay mode (`watch`, `:250`)
   reads updated `remote` addresses from `moq-relay`'s `/sessions` endpoint.
   Keep `runner/voice/network.py`'s `peer_history` and `rebinds` check
   (`:294-299`) unchanged.
4. **Update live tests in `adapters/voice-moq-native/test_live.py`**: rename
   `test_rebind_reconnects` (`:123`) to reflect single-session migration (e.g.,
   `test_rebind_migrates`), assert `manifest["connects"] == 1`, and keep the
   `rebinds == 1`, `peer_history` (`10.231.0.1:*` to `10.231.0.3:*`),
   `hop.local`, and uplink coverage checks for both `moq-native-direct` and
   `moq-native-relay`.
5. **Update docs that assume redialing or broken connections on `nat-rebind`**:
   - `adapters/voice-moq-native/README.md:39` (**Address change.** currently
     says the caller redials and keeps the old connection until the new one is
     up).
   - `runner/README.md:385-386` ("NAT-rebind callers bind the initial caller
     veth address and reconnect after the supervisor rotates it" — note that
     transports with connection migration rebind their live session while
     others reconnect).
   - `publish/voice.json:18` (`scenarios.nat-rebind.about` currently states
     `"The caller's address changes mid-sentence. Every connection tied to the old one dies."` —
     update so it does not claim migrated QUIC connections die, and drop any
     `voice-moq-native` redial note if one was added for the first run).
6. **Verify**: run
   `cargo test --locked --release --manifest-path adapters/voice-moq-native/Cargo.toml`,
   `python3 -m unittest discover -v -s adapters/voice-moq-native`,
   `just check`, and `just ci`.

## Waiting

- moq-dev/moq: [moq-dev/moq#14046](https://github.com/moq-dev/moq/issues/14046) exposes live post-migration remote addresses on accepted `moq-tokio` server sessions and in `moq-relay`'s `/sessions` endpoint. Check: [moq-dev/moq#14046](https://github.com/moq-dev/moq/issues/14046) is closed and the `moq` pin in `flake.lock` is bumped to a commit containing it.

## Hosts

- linux - two-netns netem Voice tests run on Linux

## Closes

- [moq-dev/bench#172](https://github.com/moq-dev/bench/issues/172)

## Related

- [Publish the first Voice run on bench.moq.dev/voice](/quest/m2/voice-site-and-schedule.md) - non-blocking; epoch 1 locks profiles and formulas rather than adapter behavior, and if this misses the first run the site notes that `voice-moq-native` redials
- [Take MoQ publish origin from the publisher's actual start instant](/quest/m0/moq-publish-origin.md) - also bumps the pinned `moq` flake input
- [Retire adapters/voice-moq-native into stock moq CLI and drop Cargo from flake.nix](/quest/m3/retire-voice-moq-native-crate.md) - later replaces this crate once stock `moq` CLI also supports `Client::rebind` without regressing connection migration
