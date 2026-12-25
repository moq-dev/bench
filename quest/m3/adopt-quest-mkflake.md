# [S] Adopt quest.lib.mkFlake in flake.nix

## Goal

Migrate `flake.nix` onto `quest.lib.mkFlake` (already available at the pinned
`quest` input) to drop the hand-rolled `flake-utils` system loop and inline
`mbx setup --status` / `QUEST_DEV_SHELL` shell-hook boilerplate while
preserving `nixConfig`, the `moq` and `nixpkgs-playwright` inputs/overlays,
`devShells.default`, `devShells.publish`, and `aarch64-darwin` evaluation.

## Plan

Settled 2026-12-25 (maintainer delegated `/quest-plan`):

- ✅ Adopt `quest.lib.mkFlake` in `m3` with explicit `rust = false; ts = false;
  python = false;` so `bench` keeps its exact nixpkgs `cargo`/`rustc`/`rustfmt`,
  `bun`/`nodejs_24`, and custom `python3.withPackages` environment (avoiding
  `rust-overlay` or duplicate Python environments) while inheriting
  `quest.lib.mbxShellHook`, `QUEST_DEV_SHELL`, `treefmt`, `devShells.lint`, and
  `checks.quest` (rejected: enable `mkFlake`'s Rust/TS/Python auto-presets;
  keep hand-rolled `flake-utils` and inline `mbx` shell hook).
- ✅ Drop the unused root `flake-utils` input (pointing
  `quest.inputs.flake-utils.follows = "moq/flake-utils"` so `flake.lock` does
  not add a duplicate `flake-utils` node) and move `devShells.default`'s tool
  list into `shell.packages` so `mkFlake` deduplicates overlapping all-platform
  preset tools (`just`, `git`, `jq`) by `lib.getName` while keeping
  `util-linux` in `shell.packages` so `aarch64-darwin` retains its current
  tools (`mkFlake` adds `util-linux` only on Linux) (rejected: leave tools in
  `nativeBuildInputs`, which bypasses `mkFlake`'s preset deduplication, or
  drop `util-linux` on Darwin).

Implementation steps:

1. **Migrate `outputs` to `quest.lib.mkFlake` (`flake.nix`)**:
   - Keep top-level `description`, `nixConfig`, `nixpkgs.follows = "quest/nixpkgs"`,
     `moq`, `nixpkgs-playwright`, and `quest` inputs intact.
   - Remove the unused root `flake-utils` input and set
     `quest.inputs.flake-utils.follows = "moq/flake-utils"`, refreshing
     `flake.lock` via `nix flake lock` without bumping `moq`, `nixpkgs`, or
     `quest`.
   - Call `quest.lib.mkFlake` with `inherit self nixpkgs;`,
     `systems = [ "x86_64-linux" "aarch64-linux" "aarch64-darwin" ];`,
     `rust = false;`, `ts = false;`, `python = false;`, and
     `overlays = [ playwrightOverlay ];` carrying the pinned
     `nixpkgs-playwright` `playwright-driver` 1.66.1 override.

2. **Preserve benchmark shells and drop inline hook boilerplate (`flake.nix`)**:
   - In `perSystem = { pkgs, system }:`, move `devShells.default`'s environment
     variables (`PLAYWRIGHT_BROWSERS_PATH`, `BENCH_*`, `GRADER_FONT`,
     `MEDIASOUP_WORKER_BIN`) and packages (merging `nativeBuildInputs` and
     Linux-only `iproute2`/`livekit-server` into `shell.packages`, dropping
     only the all-platform `just`/`git`/`jq` presets that `mkFlake` supplies
     everywhere while keeping `util-linux` in `shell.packages` so `mkFlake`
     deduplicates it on Linux and `aarch64-darwin` keeps its existing
     `util-linux` tools) into `shell = { ... };`.
   - Delete the inline `mbx setup --status` and `QUEST_DEV_SHELL` `shellHook`
     lines (`mkFlake` provides both automatically and runs `mbxShellHook`
     after any repo-specific `shell.shellHook`, preserving non-Linux notices if
     `one-command-repro-and-doctor.md` has landed).
   - Keep `devShells.publish = pkgs.mkShellNoCC { ... };` in `perSystem`
     unchanged (preserving `pkgs.wrangler` if `streamline-bench-workflow.md`
     has landed).

3. **Adopt `treefmt` formatter & verify `checks.quest`**:
   - `mkFlake` switches `formatter` from `pkgs.nixfmt-tree` to `treefmt`
     (`nixfmt` + `shfmt` honoring `.editorconfig`) and adds
     `checks.<system>.quest`.
   - Keep `mkFlake`'s default `treefmt` (`nixfmt` + `shfmt`), run `nix fmt` to
     cleanly format any shell script drift, update `justfile`'s `fix` comment
     accordingly, and verify `nix fmt -- --fail-on-change` passes.

4. **Verify**:
   - Evaluate all supported targets:
     `nix eval .#devShells.x86_64-linux.default.drvPath`,
     `nix eval .#devShells.aarch64-linux.default.drvPath`,
     `nix eval .#devShells.aarch64-darwin.default.drvPath`, and
     `nix eval .#devShells.x86_64-linux.publish.drvPath`.
   - Build `nix build --no-link .#checks.$(nix eval --raw --impure --expr builtins.currentSystem).quest`
     and confirm `mbx`'s Cargo shim stays ahead of toolchain `cargo` inside
     `nix develop`.
   - Run `just check` and `just ci`.

## Hosts

- linux - dev-shell and netem suite verification runs on Linux

## Closes

- [moq-dev/bench#180](https://github.com/moq-dev/bench/issues/180)

## Related

- [Scope quest.toml cache paths and move MoQ JS bundles to adapter builds](/quest/m0/scope-quest-test-cache-and-bundles.md) - also edits `flake.nix`
- [Bundle LiveKit and mediasoup JS dependencies in Nix](/quest/m1/nix-bundle-sfu-js.md) - also edits `flake.nix`
- [Add one-command repro CLI, preflight doctor, and quest-free just recipes](/quest/m1/one-command-repro-and-doctor.md) - adds a Darwin notice via `shell.shellHook` in `flake.nix`
- [Streamline bench.yml workflow and drop bun install from deploy](/quest/m1/streamline-bench-workflow.md) - adds `wrangler` to `devShells.publish` in `flake.nix`
- [Retire adapters/voice-moq-native into stock moq CLI and drop Cargo from flake.nix](/quest/m3/retire-voice-moq-native-crate.md) - later removes `cargo`/`rustc`/`rustfmt` from `flake.nix`
- [moq-dev/bench#129](https://github.com/moq-dev/bench/pull/129) - adds `jq` to `flake.nix` (`mkFlake` supplies `pkgs.jq` natively)
