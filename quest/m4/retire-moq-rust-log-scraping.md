# [S] Retire MoQ RUST_LOG regex scrapers onto structured CLI and relay telemetry

## Goal

Bring `adapters/moq_relay.py`, `adapters/moq-native/adapter.py`, and
`adapters/moq-js-direct/run` into strict compliance with `AGENTS.md` Rule 8 by
consuming structured `moq --metrics` lifecycle/encoder records and `moq-relay`
`--ready-file` / `/listeners` / `/sessions` JSON from `moq-dev/moq#14879`,
deleting every `Process.find()` `RUST_LOG` regex scraper and the legacy
pre-`#14762` microsecond metrics fallback, and tightening the Rule 8 lint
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
    (`listening addr=`, `client: connected`, `alpn=h3`, `received peer setup`,
    `encoding the video file encoder=`, `subscribe started`) with the
    structured `moq --metrics` lifecycle/encoder records (`#14879`,
    `cli-metrics-lifecycle-telemetry.md`) and `moq-relay` `--ready-file` /
    `/listeners` / `/sessions` JSON (`relay-listener-and-peer-telemetry.md`),
    removing the debug/trace `RUST_LOG` overrides.
  - Because `cli-metrics-lifecycle-telemetry.md` intentionally omits peer
    remote IP addresses and dialed IP literals from `moq --metrics` for
    privacy, direct rows (`moq-native-direct`, `moq-js-direct`) rely on
    [Move L3/L4 socket anti-bypass into runner/netns.py](/quest/m4/runner-owned-netns-anti-bypass.md)'s
    runner-owned veth flow observer for L3/L4 hop verification (`AGENTS.md`
    Rules 2–3), allowing the remaining `accepted host=... ip=...` (`accept()`)
    and `failover: connected addr=` (`session()`) log greps to be deleted
    completely with zero exceptions.
  - Drop the legacy pre-`#14762` unversioned microsecond `metric()` fallback in
    `adapters/moq-native/adapter.py` once `flake.lock` pins `#14879`.
- **Update the shared integrity lint**:
  - Delete the `rule8-rust-log-scrape` entries for `adapters/moq_relay.py`,
    `adapters/moq-native/adapter.py`, and `adapters/moq-js-direct/run` from
    `adapters/integrity_allowlist.json` (from
    [Add PR-tier static linter for AGENTS.md Rules 3 and 8](/quest/m3/static-adapter-integrity-lint.md)),
    or add the `RUST_LOG` log-scraping check to `adapters/` unit tests if the
    shared linter has not landed yet (`AGENTS.md` Rule 8).
- **Validation**:
  - Run live Linux tests for `moq-native`, `moq-js-direct`, `moq-js-relay`,
    and `voice-moq-js` (including its relay row).
  - Run `just check` and `just ci`.

## Required

- [Move L3/L4 socket anti-bypass into runner/netns.py](/quest/m4/runner-owned-netns-anti-bypass.md) - supplies runner-owned L3/L4 hop observation for direct rows (`moq-native-direct`, `moq-js-direct`) since `moq --metrics` intentionally omits peer IP addresses

## Waiting

- moq-dev/moq: wait until both [moq-dev/moq#14879](https://github.com/moq-dev/moq/issues/14879) (structured `moq --metrics` lifecycle/encoder telemetry in `quest/0.23.x/cli-metrics-lifecycle-telemetry.md`) and [`quest/0.23.x/relay-listener-and-peer-telemetry.md`](https://github.com/moq-dev/moq/blob/main/quest/0.23.x/relay-listener-and-peer-telemetry.md) (`moq-relay` `--ready-file`, `/listeners`, and `/sessions` `version`/`peer_implementation`, which lists `#14879` only as `Related`) have landed on `moq-dev/moq` `main`. Check: `#14879` is closed, `quest/0.23.x/relay-listener-and-peer-telemetry.md` is retired on upstream `main`, and `moq-relay --help` exposes `--ready-file` (bumping `flake.lock` is this quest's first implementation step).

## Hosts

- linux - live MoQ native and JS relay/direct adapter tests run on Linux

## Related

- [Retire MoQ JS voice flush workaround and WebCodecs prototype monkey-patches](/quest/m3/retire-moq-js-flush-and-prototype-patches.md) - sibling unblocked JS adapter cleanup
- [Retire Symbol.for("@moq/watch/rendered") onto @moq/watch public PCM tap](/quest/m3/retire-moq-watch-rendered-symbol.md) - sibling `#13805`-gated JS private-symbol cleanup
- [Retire adapters/voice-moq-native into stock moq CLI and drop Cargo from flake.nix](/quest/m4/retire-voice-moq-native-crate.md) - sibling upstream-gated MoQ native simplification
