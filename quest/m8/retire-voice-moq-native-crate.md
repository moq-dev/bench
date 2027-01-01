# [M] Retire adapters/voice-moq-native into stock moq CLI and drop Cargo from flake.nix

## Goal

Delete the standalone Rust crate `adapters/voice-moq-native/` (5 `.rs` files,
~1,380 LOC) once upstream `moq` CLI supports `--lookahead`, audio-only WAV
turns, and automatic QUIC connection migration, drive `moq-native-direct` and
`moq-native-relay` Voice rows through the flake's prebuilt `BENCH_MOQ_NATIVE`
binary, and remove every remaining Rust/Cargo toolchain, build branch, test
scope, and override guard from `moq-dev/bench` so zero `.rs` files or
`Cargo.toml` manifests survive in this repository.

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

Decided 2027-01-01 (maintainer, `/quest-plan` org-wide Rust exit audit):

- ✅ Keep deleting `adapters/voice-moq-native/` onto the stock `moq` CLI rather
  than rewriting it as a standalone Rattle/`snek` crate inside `moq-dev/bench`
  (rejected: rewrite `adapters/voice-moq-native/` in Rattle inside `bench`).
  Deleting the crate leaves `moq-dev/bench` with zero Rust code and zero
  bespoke native media harness (`VISION.md`, `AGENTS.md` Rule 8) while upstream
  `moq-dev/moq` migrates `moq` and `moq-relay` to native Rattle/`snek`; track
  the downstream flake/label cutover in
  [/quest/m8/adopt-native-rattle-moq-flake-package.md](/quest/m8/adopt-native-rattle-moq-flake-package.md).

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
  (automatic migration in the shipped CLI). If that upstream revision has
  already switched `moq.packages.${system}.moq` off Cargo (removing
  `buildFeatures`), guard or drop `flake.nix:71-73`'s `overrideAttrs`
  `buildFeatures` append in the same bump so `nix develop` evaluates cleanly.
  Keep this capability prerequisite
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
  the veth flow observer in `runner/flows.py` rather than `adapters/voice-moq-native/src/agent.rs`'s
  `remote_addr_handle()` `peer_history` polling.
- Delete all Rust/Cargo code, build plumbing, and test wiring from `moq-dev/bench`:
  - Delete `adapters/voice-moq-native/{Cargo.toml,Cargo.lock,build,README.md,src/}`,
    point `adapters/voice-moq-native/run` (or the Voice row registry) at
    `adapters/moq-native/adapter.py`, update `adapters/README.md`, and migrate
    `adapters/voice-moq-native/test_live.py` onto `adapters/voice_live.py`.
  - Delete the `voice-moq-native` Cargo build branch from `adapters/compile.py`,
    the `cargo build` step from `publish/ci/measure`, the Cargo-dependency
    wording from `publish/README.md:147` and `.github/workflows/bench.yml:45`,
    and the `cargo` / `voice-moq-native` entries in the native Voice build
    test in `site/test/workflow.test.ts` (lines 552 and 557, while **keeping**
    line 355's upload-job ban on `cargo` beside the publish write token).
  - In `quest.toml`, remove `[tests.voice-moq-native]`, drop `voice-moq-native`
    from `[tests.voice-moq-native-netem]`'s `after` list, drop
    `adapters/*/Cargo.toml` from `[tests.site]`, add `adapters/moq-native/**`
    and `adapters/moq_relay.py` to `[tests.voice-moq-native-netem]`
    (`quest.toml:267`), and add `adapters/moq-native/**` to
    `[tests.voice-staged-live]` (`quest.toml:292`). **Keep** `**/*.rs` and
    `**/Cargo.toml` in `[tests.cache-scopes]` (`quest.toml:20`) so adding a
    new Rust file or `Cargo.toml` anywhere in the repo always re-runs the
    zero-Rust gate.
  - Delete `cargo_inputs()`, `.rs` dependency scanning, and `cargo` entry
    parsing from `test_cache.py`, and tighten `test_no_new_cargo_crates` into a
    permanent zero-Rust gate asserting both zero `Cargo.toml` manifests and zero
    `*.rs` files in git-tracked `FILES`.
  - In `adapters/test_integrity_lint.py`, remove `adapters/voice-moq-native/src/caller.rs`
    (line 265) along with the now-dead `.rs`/`rust` lexer, nested-comment
    branch, sample, and `a.rs` rule tests (lines 18, 28, 93, 261, and rule
    cases), remove any `adapters/voice-moq-native/src/relay.rs` allowlist entry
    from `adapters/integrity_allowlist.json`, and delete
    `_check_native_override()` from `runner/quick.py` (enabling `moq-native-*`
    Voice rows with `--override-input moq`, updating `runner/README.md`).
  - Verify zero Cargo crates or `.rs` files remain in the repo, remove
    `cargo`, `rustc`, and `rustfmt` from `flake.nix`, and (with maintainer
    approval for the rule edit) remove the temporary Rust/Cargo dev-shell note
    from `AGENTS.md:29` and the retired-crate clause from `VISION.md:27`.
- Run `just check` and `just ci`, including Epoch 4 `nat-rebind` non-recovery
  coverage for both direct and relay rows.

## Waiting

- moq-dev/moq: wait until [moq-dev/moq#14912](https://github.com/moq-dev/moq/issues/14912) (faster-than-real-time WAV synthesis pacing and per-chunk audio arrival/handoff timing telemetry in `moq` CLI or `moq-agent`) and upstream [`quest/0.23.x/cli-quic-rebind.md`](https://github.com/moq-dev/moq/blob/main/quest/0.23.x/cli-quic-rebind.md) (automatic Linux `NETLINK_ROUTE` `Client::rebind` in stock `moq` CLI for rows whose epoch contract requires recovery) have both landed on `moq-dev/moq` `main`. Check: `#14912` is closed, `quest/0.23.x/cli-quic-rebind.md` is retired on upstream `main`, and stock `moq` CLI migrates live sessions on address changes while supporting faster-than-real-time audio pacing and chunk timing (bumping `flake.lock` is this quest's first implementation step).

## Hosts

- linux - two-netns netem Voice tests run on Linux

## Related

- [Retire MoQ RUST_LOG regex scrapers onto structured CLI and relay telemetry](/quest/m8/retire-moq-rust-log-scraping.md) - sibling upstream-gated native CLI/relay cleanup
- [Simplify adapters/voice-moq-js/agent.ts onto headless Node/Bun @moq audio API](/quest/m8/simplify-voice-moq-js-agent-headless.md) - sibling upstream-gated Voice JS simplification
- [Adopt native Rattle moq flake packages and drop Cargo buildFeatures override](/quest/m8/adopt-native-rattle-moq-flake-package.md) - follow-up cutover once upstream `moq` ships native Rattle binaries
- [kixel-ai/rattle#248](https://github.com/kixel-ai/rattle/issues/248) - read-only `NETLINK_ROUTE` multicast watcher needed when upstream `moq-cli` moves automatic QUIC rebind to native Rattle
- [kixel-ai/snek#951](https://github.com/kixel-ai/snek/issues/951) - hosted `mir2llvm` `symlink`/`readlink`, `sendto`/`recvfrom`, and `NETLINK_ROUTE` syscalls needed for hosted native Rattle `moq` CLI
