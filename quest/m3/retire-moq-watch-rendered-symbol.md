# [S] Retire Symbol.for("@moq/watch/rendered") onto @moq/watch public PCM tap

## Goal

Remove the private `globalThis[Symbol.for("@moq/watch/rendered")]` reach-in in
`adapters/voice-moq-js/page.js` by switching to `@moq/watch`'s public
post-gain played-audio PCM output tap once `moq-dev/moq#13805` lands, and
tighten the Rule 8 lint check banning `Symbol.for("@moq/` private-symbol
reach-ins (`AGENTS.md` Rule 8).

## Plan

Decided 2026-12-28 (maintainer, `/quest-plan` in PR `#258`; split during
`/quest-plan` parallel-unblocking audit):

- ✅ Split the `Symbol.for("@moq/watch/rendered")` retirement into its own
  narrow quest waiting strictly on
  [moq-dev/moq#13805](https://github.com/moq-dev/moq/issues/13805) (which
  closes on upstream `quest/0.23.x/browser-audio-tap-and-system-aec.md`) so it
  does not wait on `#14879` Rust telemetry or the separate `[L]`
  `quest/0.23.x/agent/js.md` headless package (rejected: bundle all upstream
  MoQ JS and Rust cleanups under one wait).

Implementation steps:

- Bump the `moq` flake input in `flake.lock` to a revision carrying
  [moq-dev/moq#13805](https://github.com/moq-dev/moq/issues/13805) (upstream
  `quest/0.23.x/browser-audio-tap-and-system-aec.md`).
- Replace the `globalThis[Symbol.for("@moq/watch/rendered")]` worklet hook in
  `adapters/voice-moq-js/page.js` with `@moq/watch`'s public post-gain
  played-audio PCM tap (preserving exact `missing_ms`, `SpeakerClock`,
  `first_playout`, and recorded PCM fidelity).
- Delete the `rule8-private-symbol` entry for `adapters/voice-moq-js/page.js`
  from `adapters/integrity_allowlist.json` (from
  [Add PR-tier static linter for AGENTS.md Rules 3 and 8](/quest/m3/static-adapter-integrity-lint.md)),
  or add the `Symbol.for("@moq/` check to `adapters/` unit tests if the shared
  linter has not landed yet (`AGENTS.md` Rule 8).
- Run live Linux tests for `voice-moq-js`, plus `just check` and `just ci`.

## Required

- [Publish the first A/V run and launch bench.moq.dev](/quest/m1/site-and-schedule.md) - keeps the published A/V path frozen until launch

## Waiting

- moq-dev/moq: wait until [moq-dev/moq#13805](https://github.com/moq-dev/moq/issues/13805) (public post-gain played-audio PCM output tap on `@moq/watch` retiring `Symbol.for("@moq/watch/rendered")`, owned by `quest/0.23.x/browser-audio-tap-and-system-aec.md`) is closed on `moq-dev/moq` `main`. Check: `#13805` is closed on upstream `main` (bumping `flake.lock` is this quest's first implementation step).

## Hosts

- linux - live Chromium `voice-moq-js` tests run on Linux

## Related

- [Retire MoQ JS voice flush workaround and WebCodecs prototype monkey-patches](/quest/m3/retire-moq-js-flush-and-prototype-patches.md) - sibling unblocked JS adapter cleanup
- [Simplify adapters/voice-moq-js/agent.ts onto headless Node/Bun @moq audio API](/quest/m3/simplify-voice-moq-js-agent-headless.md) - sibling `0.23.x` headless JS agent simplification
- [Retire MoQ RUST_LOG regex scrapers onto structured CLI and relay telemetry](/quest/m4/retire-moq-rust-log-scraping.md) - sibling `#14879`-gated Rust telemetry cleanup
- [Verify voice-moq-js reliability after memory fixes](/quest/m3/fix-voice-moq-js-memory-and-flakes.md) - touches `adapters/voice-moq-js/`
