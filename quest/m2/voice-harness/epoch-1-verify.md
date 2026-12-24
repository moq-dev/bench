# [XS] Finish verifying the 0.22.x voice-epoch-1 contenders end-to-end

## Goal

Finish verifying every `voice-epoch-1` row through `runner/voice/` and
`grader/voice/`: record the scenarios no row has run yet, measure the MoQ rows
again on the next `moq` pin, and package one complete recorded matrix. This
unlocks the `bench.moq.dev/voice` launch without waiting on `0.23` barge-in or
`0.24` Wasm AEC.

## Plan

[moq-dev/bench#100](https://github.com/moq-dev/bench/pull/100) recorded seed 1 of 93 of the
385 cells through the runner's own capture, grade and gate code, and none failed.
Its description has the table. It covers Clean, `aec`, `nat-rebind`, `cold-connect-*`,
`tts-blackout-*` and `cellular-bursty` on every row that runs them, and
`cellular-deep` on all but `moq-js-relay` and `webrtc-pion-p2p`.

What remains:

- Record those two cells, then `cellular-step`, `blackout-*` with their `-tuned`
  twins, and `pareto-*` on every row.
- Measure the four MoQ rows again once the pin moves.
- Record seeds 2 and 3, and confirm the packager emits a valid
  `runs/voice-epoch-1/<run-id>/`. It packaged a complete matrix of synthetic cells and
  refused five broken ones, but it has not packaged a recorded one.
- File upstream issues on `moq-dev/moq` for any genuine MoQ gaps, never hiding
  them by tweaking profiles or adapters.

On a shared host more than half the captures void for contention, so use a quiet one
([moq-dev/bench#94](https://github.com/moq-dev/bench/issues/94)).

## Hosts

- linux - end-to-end verification includes Linux `netem`/netns WebSocket TCP contenders

## Waiting

- moq-dev/bench: the `moq` pin must include [moq-dev/moq#13555](https://github.com/moq-dev/moq/pull/13555), or the MoQ rows get measured twice. Check: `git merge-base --is-ancestor` from that merge to the `moq` rev in `flake.lock`.

## Related

- [moq-dev/bench#9](https://github.com/moq-dev/bench/issues/9) - parent Voice AI harness and contender matrix issue
- [Publish the first Voice run on bench.moq.dev/voice](/quest/m2/voice-site-and-schedule.md) - unblocked once `voice-epoch-1` verification passes
