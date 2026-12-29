# [M] Retire MoQ adapter log-regex scrapers and JS monkey-patches

## Goal

Bring all MoQ native and JS adapters into strict compliance with `AGENTS.md`
Rule 8 by consuming structured upstream telemetry from `moq`, `moq-relay`,
`@moq/publish`, and `@moq/watch`, deleting every `Process.find()` `RUST_LOG`
regex scraper, every `VideoEncoder`/`VideoDecoder`/`AudioEncoder`/`AudioDecoder`/
`EncodedAudioChunk` `.prototype` monkey-patch, and the
`Symbol.for("@moq/watch/rendered")` private-symbol reach-in.

## Plan

Decided 2026-12-28 (maintainer, `/quest-plan`):

- ✅ File the missing `moq` / `moq-relay` structured runtime telemetry request
  upstream (`moq-dev/moq#14879`), pair it with existing `moq-dev/moq#13805`
  (JS headless audio, public PCM tap/rendered stats, voice flush, and codec
  backend stats), and wait on both in `quest/m3/` to delete all remaining
  log-regex and monkey-patch hacks in `bench` (rejected: keep log regexes or
  prototype patches permanently).

Implementation steps:

- Bump the `moq` flake input in `flake.lock` to a revision carrying
  [moq-dev/moq#13805](https://github.com/moq-dev/moq/issues/13805) and
  [moq-dev/moq#14879](https://github.com/moq-dev/moq/issues/14879) (and drop
  legacy pre-`#14762` microsecond metrics fallback in
  `adapters/moq-native/adapter.py`).
- **Delete `RUST_LOG` regex scraping**:
  - Replace `Process.find()` regexes in `adapters/moq_relay.py`,
    `adapters/moq-native/adapter.py`, and `adapters/moq-js-direct/run`
    (`listening addr=`, `failover: connected addr=`, `client: connected`,
    `accepted host=`, `alpn=h3`, `received peer setup`, `encoding the video
    file encoder=`, `inbound send estimate`, `subscribe started`) with the
    structured `--metrics` / relay JSON telemetry from `#14879`, removing the
    `RUST_LOG=...=debug,moq::inbound=trace` overrides.
- **Delete JS prototype monkey-patches and private symbol reach-ins**:
  - Remove `observe()` / `backend()` prototype wrappers in
    `adapters/moq-js-relay/page.js`, `adapters/voice-moq-js/page.js`, and
    `adapters/voice-moq-js/agent.ts`, reading codec backend names directly from
    `@moq/publish` and `@moq/watch` stats (`#13805`).
  - Remove `globalThis[Symbol.for("@moq/watch/rendered")]` and manual `hush()`
    silence-padding / `EncodedAudioChunk.prototype.copyTo` sniffing in
    `adapters/voice-moq-js/page.js`, switching to `@moq/watch`'s public
    rendered-audio tap and `@moq/publish`'s voice `flush()`.
  - Simplify `adapters/voice-moq-js/agent.ts` onto the headless Bun/Node audio
    API from `#13805`.
- **Add an anti-regression lint check**:
  - Extend `adapters/` unit tests to fail if any adapter reintroduces
    `.prototype[` patching, `Symbol.for("@moq/`, or `RUST_LOG` scraping of
    internal `moq` tracing lines (`AGENTS.md` Rule 8).
- **Validation**:
  - Run live Linux tests for `moq-native`, `moq-js-direct`, `moq-js-relay`, and
    `voice-moq-js`.
  - Run `just check` and `just ci`.

## Required

- [Fix local MoQ flake override, versioned CLI metrics, and cached JS builds](/quest/m3/moq-override-and-js-build.md) - lands the `#14762` schema-v1 millisecond metrics parser before this quest bumps `flake.lock` and drops legacy microsecond fallback

## Waiting

- moq-dev/moq: wait until [moq-dev/moq#13805](https://github.com/moq-dev/moq/issues/13805) (headless `@moq/publish` & `@moq/watch` audio API, public rendered tap, voice flush, codec backend stats) and [moq-dev/moq#14879](https://github.com/moq-dev/moq/issues/14879) (structured listener, accepted/dialed peer, encoder backend, and send-estimate telemetry on `moq` and `moq-relay`) are both closed on `moq-dev/moq` `main`. Check: both issues are closed on upstream `main` (bumping `flake.lock` is this quest's first implementation step).

## Hosts

- linux - live MoQ native and JS adapter tests run on Linux

## Related

- [Retire adapters/voice-moq-native into stock moq CLI and drop Cargo from flake.nix](/quest/m3/retire-voice-moq-native-crate.md) - sibling upstream-gated MoQ adapter simplification
