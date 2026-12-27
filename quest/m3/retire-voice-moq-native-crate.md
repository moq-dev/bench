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

- Bump the `moq` flake input to a revision carrying
  [moq-dev/moq#13803](https://github.com/moq-dev/moq/issues/13803),
  [moq-dev/moq#13806](https://github.com/moq-dev/moq/issues/13806) (already on
  `main`),
  [moq-dev/moq#13807](https://github.com/moq-dev/moq/issues/13807) (already on
  `main` via [moq-dev/moq#14005](https://github.com/moq-dev/moq/pull/14005)),
  [moq-dev/moq#14046](https://github.com/moq-dev/moq/issues/14046) (live
  post-migration remote addresses on server sessions and `moq-relay`
  `/sessions`), and stock `moq` CLI support for calling `Client::rebind` on
  interface address changes so retirement does not regress QUIC connection
  migration.
- Add a Voice mode to `adapters/moq-native/adapter.py` (sharing `moq-relay`
  spawning, log/metrics reading, and `BENCH_MOQ_NATIVE` version pinning)
  covering both `moq-native-direct` and `moq-native-relay` with `--lookahead`,
  `--max-latency`, `--audio-kind voice`, mono WAV output, `--tts-speed`
  synthesis pacing, and QUIC connection migration on `nat-rebind`.
- Delete `adapters/voice-moq-native/{Cargo.toml,Cargo.lock,build,src/}`,
  migrate its live test onto `adapters/voice_live.py`, and remove its `cargo
  build` / `cargo test` entries from `.github/workflows/bench.yml` and
  `quest.toml`.
- `voice-moq-native` is the last Cargo crate. Verify zero remain in the repo and
  remove `cargo`, `rustc`, and `rustfmt` from `flake.nix` (plus the Cargo/Rust
  dev-shell note in `AGENTS.md`). Quest supplies the `mbx` shim hook.
- Run `just check` and `just ci`.

## Waiting

- moq-dev/moq: wait until [moq-dev/moq#13803](https://github.com/moq-dev/moq/issues/13803) (`moq play --lookahead` and auto-delay bounds), [moq-dev/moq#14046](https://github.com/moq-dev/moq/issues/14046) (live post-migration remote addresses on accepted server sessions and `moq-relay` `/sessions`), and stock `moq` CLI support for calling `Client::rebind` on address changes (so retirement does not regress single-session QUIC connection migration; [moq-dev/moq#13806](https://github.com/moq-dev/moq/issues/13806) and [moq-dev/moq#13807](https://github.com/moq-dev/moq/issues/13807) have already landed on `main`) are all on `moq-dev/moq` `main` and pinned in `flake.lock`. Check: `#13803` and `#14046` are closed, `moq play --help` exposes `--lookahead`, and stock `moq` CLI migrates live sessions on address changes instead of redialing.

## Hosts

- linux - two-netns netem Voice tests run on Linux

## Related

- [Migrate voice-moq-native sessions with Client::rebind](/quest/m2/voice-harness/native-rebind.md) - adopts `Client::rebind` in the standalone crate first; stock `moq` CLI must match its single-session migration before retirement
- [moq-dev/moq#13805](https://github.com/moq-dev/moq/issues/13805) - related upstream JS headless audio API that can later simplify `adapters/voice-moq-js/`
