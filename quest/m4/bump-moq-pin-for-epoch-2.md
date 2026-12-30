# [S] Bump moq flake pin for Epoch 2 bounded auto delay

## Goal

Update the pinned `moq` Nix flake input in `flake.lock` past
[moq-dev/moq#14779](https://github.com/moq-dev/moq/pull/14779) (closing
[moq-dev/moq#13803](https://github.com/moq-dev/moq/issues/13803), which landed
bounded `{ min?, max? }` automatic playback delay in `@moq/watch` alongside
Rust `moq play --delay-min`/`--delay-max` from
[moq-dev/moq#14000](https://github.com/moq-dev/moq/pull/14000)), fix any
breaking API or telemetry adjustments required by the new pin, and verify all
MoQ A/V and Voice adapters build and pass live Linux tests without altering
immutable Epoch 1 runs.

## Plan

Decided 2026-12-29 (maintainer, `/quest-plan`):

- ✅ Preserve the A/V Epoch 1 pre-launch freeze by gating the Epoch 2 `moq` pin
  bump on the A/V Epoch 1 launch (now published) rather than changing `flake.lock`
  before first A/V publication (rejected: reopen Epoch 1 before launching).
- ✅ Keep the `flake.lock` pin bump in its own `[S]` quest so upstream API
  drift between `df49b28cc` and newer `moq-dev/moq` `main` is isolated and
  verified before wiring latency-budget sweeps.

Implementation steps:

- Run `nix flake update moq` to bump `flake.lock` to a `moq-dev/moq` `main`
  revision that includes
  [moq-dev/moq#14779](https://github.com/moq-dev/moq/pull/14779) (bounded
  automatic playback delay for `@moq/watch` and `<moq-watch>`).
- Verify `moq play --help` exposes `--delay-min`, `--delay-max`, and
  `--lookahead`, and confirm `@moq/watch` builds cleanly inside
  `.tmp/moq-js-relay` and `adapters/voice-moq-js/` (applying any small
  mechanical adjustments required by breaking changes in the bumped revision,
  such as `@moq/watch` `Delay` type handling or `moq --metrics` output).
- Confirm retained Epoch 1 synthetic/published fixtures and `runner/matrix.py`
  pin checks (`MOQ_REV`) pass unchanged.
- Run live Linux tests for `moq-native`, `moq-js-direct`, `moq-js-relay`, and
  `voice-moq-js`, then run `just check` and `just ci`.
- **Promote `release/bench` as a pin-bump cutover** (if
  [Publish scheduled runs from a fast-forwarded release/bench ref](/quest/m3/decouple-cron-release-ref.md)
  has landed): publish or close out any kept sealed run before merging the pin
  bump, then after merge run green default `rehearse` sweeps on that exact
  `main` commit for every cron-enabled suite (`av` and `voice`) and
  fast-forward `release/bench` before the next scheduled cron so `action ==
  'publish'` recovery on `main` never mismatches a sealed run's `moq` pin.

## Hosts

- linux - live MoQ native and JS adapter tests and Nix flake builds run on Linux

## Related

- [Wire MoQ bounded auto delay and add A/V Epoch 2 latency-budget sweeps](/quest/m4/av-epoch-2-latency-budget-sweeps.md) - consumes the bumped `moq` pin to wire `--delay-min`/`--delay-max` and `@moq/watch` `{ min, max }`
- [Publish scheduled runs from a fast-forwarded release/bench ref](/quest/m3/decouple-cron-release-ref.md) - requires rehearsing every cron-enabled suite and promoting `release/bench` after any `flake.lock` `moq` pin bump

## Waiting

- Maintainer (action): Before merging this pin bump, close or publish any kept sealed run. After the release-ref cutover lands in [PR #299](https://github.com/moq-dev/bench/pull/299), rehearse both cron-enabled suites on the resulting main commit and fast-forward `release/bench` before the next scheduled cron. Verify the promoted ref has this `moq` revision and matches the measured commit.
