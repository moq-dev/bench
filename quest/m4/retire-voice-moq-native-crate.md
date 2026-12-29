# [M] Retire adapters/voice-moq-native into stock moq CLI and drop Cargo from flake.nix

## Goal

Delete the 1,403-LoC standalone Rust crate `adapters/voice-moq-native/` once
upstream `moq` CLI supports `--lookahead`, audio-only WAV turns, and QUIC
connection migration, drive `moq-native-direct` and `moq-native-relay` Voice
rows through the flake's prebuilt `BENCH_MOQ_NATIVE` binary, and remove the
last Rust/Cargo toolchain from `flake.nix`.

## Plan

Decided 2026-12-24 (maintainer, `/quest-plan`):

- ✅ Plan a waiting quest gated on upstream
  [moq-dev/moq#13803](https://github.com/moq-dev/moq/issues/13803),
  [moq-dev/moq#13806](https://github.com/moq-dev/moq/issues/13806), and
  [moq-dev/moq#13807](https://github.com/moq-dev/moq/issues/13807) to fold
  `voice-moq-native` into `adapters/moq-native/` and delete the last Rust build
  from `moq-dev/bench` (rejected: keep `voice-moq-native` as a standalone Rust
  crate). Directly aligns with `AGENTS.md` (*"Consume `moq` and `moq-relay`
  from the pinned `moq` Nix flake input"*).

Implementation steps:

- Already landed on `moq-dev/moq` `main` (verified 2026-12-28):
  [moq-dev/moq#13803](https://github.com/moq-dev/moq/issues/13803) (`#13826`,
  `#14000`, `#14779`),
  [moq-dev/moq#13806](https://github.com/moq-dev/moq/issues/13806),
  [moq-dev/moq#13807](https://github.com/moq-dev/moq/issues/13807) (`#14005`),
  and [moq-dev/moq#14046](https://github.com/moq-dev/moq/issues/14046)
  (`#14479`).
- Bump the `moq` flake input to a revision carrying
  [moq-dev/moq#14912](https://github.com/moq-dev/moq/issues/14912)
  (faster-than-real-time WAV synthesis pacing and per-chunk audio
  arrival/handoff timestamps) and upstream
  [`quest/0.23.x/cli-quic-rebind.md`](https://github.com/moq-dev/moq/blob/main/quest/0.23.x/cli-quic-rebind.md)
  (automatic migration in the shipped CLI). Keep this capability prerequisite
  after Epoch 4 cutover so the replacement CLI can handle address changes
  without adapter intervention. It is separate from the outcome of a run.
  Epoch 3 requires live migration. Epoch 4 disables the crate's manual
  `Client::rebind` loop and measures whatever the shipped stack does.
- Add a Voice mode to `adapters/moq-native/adapter.py` (sharing `moq-relay`
  spawning, log/metrics reading, and `BENCH_MOQ_NATIVE` version pinning)
  covering both `moq-native-direct` and `moq-native-relay` with `--lookahead`,
  `--max-latency`, `--audio-kind voice`, mono WAV output, `--tts-speed`
  synthesis pacing and the existing Epoch 4 recovery deadlines on both ends.
  For non-recovery retain the partial prompt and empty reply evidence, record
  `rebinds = 0`, preserve any genuinely observed `rebind_detected_ms` (or
  `null` when undetected), and grade the outage.
- Because stock `moq` CLI omits peer remote IPs from `--metrics` and
  has no `/sessions` endpoint on direct `--listen` mode, direct-row `nat-rebind`
  source-IP transition verification (`10.231.0.1 -> 10.231.0.3`) relies on
  [Move L3/L4 socket anti-bypass into runner/netns.py](/quest/m4/runner-owned-netns-anti-bypass.md)'s
  runner-owned veth flow observer rather than `adapters/voice-moq-native/src/agent.rs`'s
  `remote_addr_handle()` `peer_history` polling.
- Delete `adapters/voice-moq-native/{Cargo.toml,Cargo.lock,build,src/}`,
  migrate its live test onto `adapters/voice_live.py`, and remove its `cargo
  build` / `cargo test` entries from `.github/workflows/bench.yml` and
  `quest.toml`.
- `voice-moq-native` is the last Cargo crate. Verify zero remain in the repo and
  remove `cargo`, `rustc`, and `rustfmt` from `flake.nix` (plus the Cargo/Rust
  dev-shell note in `AGENTS.md`). Quest supplies the `mbx` shim hook.
- Run `just check` and `just ci`, including Epoch 4 `nat-rebind` non-recovery
  coverage for both direct and relay rows.

## Required

- [Move L3/L4 socket anti-bypass into runner/netns.py](/quest/m4/runner-owned-netns-anti-bypass.md) - provides runner-owned `nat-rebind` source-IP transition verification for direct `moq --listen` Voice rows without `remote_addr_handle()` polling in a custom Rust crate

## Waiting

- moq-dev/moq: wait until [moq-dev/moq#14912](https://github.com/moq-dev/moq/issues/14912) (faster-than-real-time WAV synthesis pacing and per-chunk audio arrival/handoff timing telemetry in `moq` CLI or `moq-agent`) and upstream [`quest/0.23.x/cli-quic-rebind.md`](https://github.com/moq-dev/moq/blob/main/quest/0.23.x/cli-quic-rebind.md) (automatic Linux `NETLINK_ROUTE` `Client::rebind` in stock `moq` CLI for rows whose epoch contract requires recovery) have both landed on `moq-dev/moq` `main`. Check: `#14912` is closed, `quest/0.23.x/cli-quic-rebind.md` is retired on upstream `main`, and stock `moq` CLI migrates live sessions on address changes while supporting faster-than-real-time audio pacing and chunk timing (bumping `flake.lock` is this quest's first implementation step).

## Hosts

- linux - two-netns netem Voice tests run on Linux

## Related

- [Retire MoQ RUST_LOG regex scrapers onto structured CLI and relay telemetry](/quest/m4/retire-moq-rust-log-scraping.md) - sibling upstream-gated native CLI/relay cleanup
- [Simplify adapters/voice-moq-js/agent.ts onto headless Node/Bun @moq audio API](/quest/m3/simplify-voice-moq-js-agent-headless.md) - sibling upstream-gated Voice JS simplification
