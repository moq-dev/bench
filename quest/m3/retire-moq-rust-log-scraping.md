# [S] Retire MoQ RUST_LOG regex scrapers onto structured CLI and relay telemetry

## Goal

Bring `adapters/moq_relay.py`, `adapters/moq-native/adapter.py`, and
`adapters/moq-js-direct/run` into strict compliance with `AGENTS.md` Rule 8 by
consuming structured `moq --metrics` lifecycle/encoder records and `moq-relay`
`--ready-file` / `/listeners` / `/sessions` JSON from `moq-dev/moq#14879`,
deleting every `Process.find()` `RUST_LOG` regex scraper and the legacy
pre-`#14762` microsecond metrics fallback, and adding an anti-regression lint
check banning `RUST_LOG` scraping of internal `moq` tracing lines.

## Plan

Decided 2026-12-28 (maintainer, `/quest-plan` in PR `#258`; split during
`/quest-plan` parallel-unblocking audit):

- ✅ Split the Rust CLI/relay `RUST_LOG` scraping retirement out of the former
  monolithic `retire-moq-adapter-hacks.md` quest so it can run as soon as
  [moq-dev/moq#14879](https://github.com/moq-dev/moq/issues/14879) closes
  without waiting on unrelated JS `@moq/watch` / `@moq/agent` work in `#13805`
  (rejected: couple Rust telemetry retirement to JS PCM tap and headless audio).

Implementation steps:

- Bump the `moq` flake input in `flake.lock` to a revision carrying
  [moq-dev/moq#14879](https://github.com/moq-dev/moq/issues/14879) (upstream
  `quest/0.23.x/cli-metrics-lifecycle-telemetry.md` and
  `quest/0.23.x/relay-listener-and-peer-telemetry.md`).
- **Delete `RUST_LOG` regex scraping**:
  - Replace `Process.find()` regexes in `adapters/moq_relay.py`,
    `adapters/moq-native/adapter.py`, and `adapters/moq-js-direct/run`
    (`listening addr=`, `failover: connected addr=`, `client: connected`,
    `accepted host=`, `alpn=h3`, `received peer setup`, `encoding the video
    file encoder=`, `subscribe started`) with the structured `moq --metrics`
    lifecycle/encoder records and `moq-relay` `--ready-file` / `/listeners` /
    `/sessions` JSON from `#14879`, removing the debug/trace `RUST_LOG`
    overrides.
  - Drop the legacy pre-`#14762` unversioned microsecond `metric()` fallback in
    `adapters/moq-native/adapter.py` once `flake.lock` pins `#14879`.
- **Add an anti-regression lint check**:
  - Extend `adapters/` unit tests to fail if any adapter reintroduces
    `RUST_LOG` scraping of internal `moq` tracing lines (`AGENTS.md` Rule 8).
- **Validation**:
  - Run live Linux tests for `moq-native`, `moq-js-direct`, and `moq-js-relay`.
  - Run `just check` and `just ci`.

## Waiting

- moq-dev/moq: wait until [moq-dev/moq#14879](https://github.com/moq-dev/moq/issues/14879) (structured `moq --metrics` lifecycle/encoder telemetry and `moq-relay` `--ready-file` / `/listeners` / `/sessions` peer metadata) is closed on `moq-dev/moq` `main`. Check: `#14879` is closed on upstream `main` (bumping `flake.lock` is this quest's first implementation step).

## Hosts

- linux - live MoQ native and JS relay/direct adapter tests run on Linux

## Related

- [Retire MoQ JS voice flush workaround and WebCodecs prototype monkey-patches](/quest/m3/retire-moq-js-flush-and-prototype-patches.md) - sibling unblocked JS adapter cleanup
- [Retire Symbol.for("@moq/watch/rendered") onto @moq/watch public PCM tap](/quest/m3/retire-moq-watch-rendered-symbol.md) - sibling `#13805`-gated JS private-symbol cleanup
- [Retire adapters/voice-moq-native into stock moq CLI and drop Cargo from flake.nix](/quest/m3/retire-voice-moq-native-crate.md) - sibling upstream-gated MoQ native simplification
