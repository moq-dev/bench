# [S] Simplify adapters/voice-moq-js/agent.ts onto headless Node/Bun @moq audio API

## Goal

Replace the custom WebCodecs/libav.js `AudioEncoder`/`AudioDecoder`/
`Container.Legacy` media loop in `adapters/voice-moq-js/agent.ts` with the
shipped headless Node/Bun `@moq/publish` & `@moq/watch` audio API once upstream
`moq-dev/moq` lands `quest/0.23.x/agent/js.md`, keeping `adapters/voice-moq-js/`
paper-thin over shipped SDKs (`AGENTS.md` Rule 8).

## Plan

Decided 2026-12-28 (maintainer, `/quest-plan` in PR `#258`; split during
`/quest-plan` parallel-unblocking audit):

- ✅ Track the `adapters/voice-moq-js/agent.ts` headless simplification
  separately from
  [moq-dev/moq#13805](https://github.com/moq-dev/moq/issues/13805) because
  upstream moved Node/Bun headless audio into
  [`quest/0.23.x/agent/js.md`](https://github.com/moq-dev/moq/blob/main/quest/0.23.x/agent/js.md)
  (which is only `Related` to `#13805`, while
  `quest/0.23.x/browser-audio-tap-and-system-aec.md` closes `#13805`
  independently). Splitting prevents false early unblocking when `#13805`
  closes and keeps `Symbol.for("@moq/watch/rendered")` retirement from waiting
  on the `[L]` `@moq/agent` package (rejected: keep bundled with `#13805` and
  `#14879`).

Implementation steps:

- Bump the `moq` flake input in `flake.lock` to a revision carrying upstream
  `quest/0.23.x/agent/js.md`'s headless Node/Bun `@moq/publish` and
  `@moq/watch` audio support.
- Refactor `adapters/voice-moq-js/agent.ts` to publish synthesized PCM and
  consume decoded uplink PCM through the shipped headless `@moq/publish` and
  `@moq/watch` APIs rather than manually wiring `Container.Legacy.Producer`,
  `Container.Consumer`, `Json.Snapshot`, and `Libav.polyfill()` boilerplate.
- Preserve exact runtime evidence (`arrivals`, `timestamps`, `uplink_bytes`,
  `gaps`, `subscriptions`, `rendition`, `max_latency_ms`, `reply`, `sessions`,
  `encoder_backend`, `decoder_backend`, `bun`, `timed_out`) and the timeout /
  abort behavior. A timed-out Epoch 4 call must retain `timed_out = true`,
  `recovered = false`, and an empty reply manifest instead of being treated as
  recovered.
- Run `python3 -m unittest discover -v -s adapters/voice-moq-js`, `just check`,
  and `just ci` on Linux.

## Required

- [Publish the first A/V run and launch bench.moq.dev](/quest/m1/site-and-schedule.md) - keeps the published A/V path frozen until launch

## Waiting

- moq-dev/moq: wait until upstream [`quest/0.23.x/agent/js.md`](https://github.com/moq-dev/moq/blob/main/quest/0.23.x/agent/js.md) (headless Node/Bun audio support in `@moq/publish` and `@moq/watch` with local offline Opus backend) lands on `moq-dev/moq` `main`. Check: `quest/0.23.x/agent/js.md` is retired on `moq-dev/moq` `main` and `@moq/publish` / `@moq/watch` run audio headlessly in Bun without browser DOM globals (bumping `flake.lock` is this quest's first implementation step).

## Hosts

- linux - live Bun and Chromium `voice-moq-js` tests run on Linux

## Related

- [Retire MoQ JS voice flush workaround and WebCodecs prototype monkey-patches](/quest/m3/retire-moq-js-flush-and-prototype-patches.md) - sibling unblocked JS adapter cleanup
- [Retire Symbol.for("@moq/watch/rendered") onto @moq/watch public PCM tap](/quest/m3/retire-moq-watch-rendered-symbol.md) - sibling `#13805`-gated JS private-symbol cleanup
- [Retire adapters/voice-moq-native into stock moq CLI and drop Cargo from flake.nix](/quest/m4/retire-voice-moq-native-crate.md) - sibling upstream-gated native Voice simplification
