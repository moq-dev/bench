# m8: upstream moq 0.23.x Rule 8 adapter retirements

## Goal

Retire every temporary `AGENTS.md` Rule 8 adapter allowlist entry and bespoke
Voice media harness once upstream `moq-dev/moq` `0.23.x` ships the public
telemetry, PCM tap, headless JS audio, and CLI WAV/rebind APIs—removing
`RUST_LOG` scraping, `Symbol.for("@moq/watch/rendered")`, the custom
`voice-moq-js` WebCodecs/libav loop, and the standalone `voice-moq-native`
Cargo crate (dropping Rust/Cargo from `flake.nix`).

## Plan

Grouping these four upstream-blocked `moq-dev/moq` `0.23.x` retirements in one
milestone keeps `m3` and `m4` free to complete once local stabilization and A/V
Epoch 2 land, while keeping every upstream wait visible to `quest waiting` so
each retirement runs immediately as its upstream blocker closes.
