# [S] Adopt native Rattle moq flake packages and drop Cargo buildFeatures override

## Goal

Once upstream `moq-dev/moq` replaces its Cargo-built `moq` and `moq-relay` Nix
packages with native Rattle/`snek` builds, drop `flake.nix`'s Cargo-specific
`overrideAttrs (old: { buildFeatures = old.buildFeatures ++ [ "kodecs-h264-encode" ]; })`
override, consume the native-Rattle `moq` and `moq-relay` binaries cleanly from
the pinned `moq` flake input with software `kodecs-h264` encoding (no
`openh264`), and update human-facing stack labels from `"Rust moq"` /
`"pure-Rust kodecs-h264"` to native Rattle without altering historical
published epochs (`AGENTS.md` Rule 6).

## Plan

Decided 2027-01-01 (maintainer, `/quest-plan` org-wide Rust exit audit):

- ✅ Track upstream `moq-dev/moq`'s native Rattle/`snek` binary cutover as a
  separate downstream quest gated on
  [/quest/m8/retire-voice-moq-native-crate.md](/quest/m8/retire-voice-moq-native-crate.md)
  so `moq-dev/bench` drops its Cargo `buildFeatures` override and stale
  `"Rust moq"` labels cleanly as soon as upstream `moq` ships non-Cargo
  packages (rejected: leave `flake.nix:71-73`'s Cargo `buildFeatures` override
  untracked until a pin bump breaks).

Implementation steps:

- Bump the `moq` flake input in `flake.lock` to the upstream `moq-dev/moq`
  revision shipping native Rattle/`snek` `packages.${system}.moq` and
  `packages.${system}.moq-relay` (with pure-Rattle `kodecs-h264` software
  encoding enabled without `openh264`, preserving `AGENTS.md`'s GPU-less host
  invariant).
- Replace `flake.nix:71-73`'s Cargo-only
  `moq.packages.${system}.moq.overrideAttrs (old: { buildFeatures = old.buildFeatures ++ [ "kodecs-h264-encode" ]; })`
  with the upstream native-Rattle package attribute (or plain
  `moq.packages.${system}.moq` once software `kodecs-h264` encoding is
  built-in/selected via the upstream Nix interface). Note: if upstream `moq`
  `main` drops `buildFeatures` before
  [/quest/m8/retire-voice-moq-native-crate.md](/quest/m8/retire-voice-moq-native-crate.md)
  lands, `flake.nix:71-73` can be guarded with `if old ? buildFeatures` in a
  small standalone PR so `--override-input moq` (`just quick` and nightly
  tracking) never fails to evaluate while `flake.lock` stays pinned.
- Update human-facing stack and encoder copy in `publish/catalog.json`
  (`moq-native-direct`, `moq-native-relay`, `moq-js-direct`, and the
  `kodecs-h264` VMAF note), `publish/voice.json` (`moq-native-direct`,
  `moq-native-relay`), `README.md`, `adapters/moq-native/README.md`, and
  `adapters/moq-js-direct/README.md` to name native Rattle `moq` /
  `kodecs-h264` instead of `"Rust moq"` / `"pure-Rust kodecs-h264"`. Keep
  `adapter.json` keys, runtime-observed `encoder_backend`/`decoder_backend`
  reporting (`AGENTS.md` Rule 3), and historical published R2 runs untouched
  (`AGENTS.md` Rule 6).
- With maintainer approval for the rule edit, update `"pure-Rust"` wording in
  `AGENTS.md:28` and `VISION.md:14` to match the native Rattle `kodecs-h264`
  encoder.
- Verify `nix flake check` (or `nix develop --command just check`), `just site`,
  and `just ci` on Linux, confirming live A/V and Voice `moq-native-*` rows
  report runtime-observed software `kodecs-h264` and Opus backends with zero
  `openh264` fallback.

## Waiting

- moq-dev/moq: wait until upstream `moq-dev/moq` ships native Rattle/`snek` `packages.${system}.moq` and `packages.${system}.moq-relay` with pure-Rattle `kodecs-h264` software encoding (retiring the Cargo `buildFeatures = [ "kodecs-h264-encode" ]` Nix derivation). Check: `nix eval github:moq-dev/moq#packages.x86_64-linux.moq --apply 'p: p ? buildFeatures'` returns `false` and `moq-dev/moq` `packages.x86_64-linux.moq` provides software `kodecs-h264` encoding without `openh264`.

## Required

- [Retire adapters/voice-moq-native into stock moq CLI and drop Cargo from flake.nix](/quest/m8/retire-voice-moq-native-crate.md) - `adapters/voice-moq-native/Cargo.toml` pins Rust crates from `moq-dev/moq` and must be deleted before `flake.lock` moves to a Rust-free upstream `moq` revision

## Hosts

- linux - live two-netns `moq-native` A/V and Voice adapter tests run on Linux

## Related

- [kixel-ai/rattle#248](https://github.com/kixel-ai/rattle/issues/248) - read-only `NETLINK_ROUTE` multicast watcher needed by native Rattle `moq` CLI for event-driven QUIC rebind
- [kixel-ai/snek#951](https://github.com/kixel-ai/snek/issues/951) - hosted `mir2llvm` `symlink`/`readlink`, `sendto`/`recvfrom`, and `NETLINK_ROUTE` syscalls needed for hosted native Rattle `moq` CLI
