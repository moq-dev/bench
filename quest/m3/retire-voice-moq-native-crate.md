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
  [moq-dev/moq#13806](https://github.com/moq-dev/moq/issues/13806), and
  [moq-dev/moq#13807](https://github.com/moq-dev/moq/issues/13807).
- Add a Voice mode to `adapters/moq-native/adapter.py` (sharing `moq-relay`
  spawning, log/metrics reading, and `BENCH_MOQ_NATIVE` version pinning)
  covering both `moq-native-direct` and `moq-native-relay` with `--lookahead`,
  `--max-latency`, `--audio-kind voice`, mono WAV output, `--tts-speed`
  synthesis pacing, and QUIC connection migration on `nat-rebind`.
- Delete `adapters/voice-moq-native/{Cargo.toml,Cargo.lock,build,src/}`,
  migrate its live test onto `adapters/voice_live.py`, and remove its `cargo
  build` / `cargo test` entries from `.github/workflows/bench.yml` and
  `quest.toml`.
- Since [Drop the 4 DIY native WebRTC A/V rows](/quest/m0/drop-diy-webrtc-av.md)
  also removed `webrtc-str0m-p2p`, verify zero Cargo crates remain in the repo
  and remove `cargo`, `rustc`, `rustfmt`, and the `mbx` Cargo shim from
  `flake.nix` (plus the Cargo/Rust dev-shell note in `AGENTS.md`).
- Run `just check` and `just ci`.

## Waiting

- moq-dev/moq: wait until [moq-dev/moq#13803](https://github.com/moq-dev/moq/issues/13803) (`moq play --lookahead` and auto-delay bounds), [moq-dev/moq#13806](https://github.com/moq-dev/moq/issues/13806) (`moq-cli` machine-readable metrics, mono `--output-audio`, `--audio-kind`), and [moq-dev/moq#13807](https://github.com/moq-dev/moq/issues/13807) (`moq-tokio` QUIC connection migration) land on `moq-dev/moq` `main` and are pinned in `flake.lock`. Check: all three issues are closed and `moq play --help` exposes `--lookahead`.

## Hosts

- linux - two-netns netem Voice tests run on Linux

## Required

- [Drop the 4 DIY native WebRTC A/V rows (Pion and str0m)](/quest/m0/drop-diy-webrtc-av.md) - removes `webrtc-str0m-p2p` so retiring `voice-moq-native` drops the final Rust crate and Cargo toolchain from `flake.nix`

## Related

- [moq-dev/moq#13805](https://github.com/moq-dev/moq/issues/13805) - related upstream JS headless audio API that can later simplify `adapters/voice-moq-js/`
