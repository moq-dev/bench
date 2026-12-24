# [XS] Finish verifying the 0.22.x voice-epoch-1 contenders end-to-end

## Goal

Finish verifying every `voice-epoch-1` row through `runner/voice/` and
`grader/voice/`: record the scenarios no row has run yet, measure the MoQ rows
again on the current `moq` pin, and package one complete recorded matrix. This
unlocks the `bench.moq.dev/voice` launch without waiting on `0.23` barge-in or
`0.24` Wasm AEC.

## Plan

Two PRs recorded seed 1 cells through the runner's own capture, grade and gate code, and
none failed. Their descriptions have the tables.

- [moq-dev/bench#100](https://github.com/moq-dev/bench/pull/100) covers Clean, `aec`,
  `nat-rebind`, `cold-connect-*`, `tts-blackout-*` and `cellular-bursty` on every row that
  runs them, and `cellular-deep` on all but `moq-js-relay` and `webrtc-pion-p2p`. Its MoQ
  rows predate the current pin.
- [moq-dev/bench#106](https://github.com/moq-dev/bench/pull/106) covers `cellular-step`,
  `blackout-*` and `pareto-*`, on the current pin
  ([moq-dev/moq#13555](https://github.com/moq-dev/moq/pull/13555) included). It has them
  whole for `moq-native-direct`, `moq-js-direct`, `webrtc-chrome-default` and
  `webrtc-livekit-sfu`, all but `pareto-500-*` for `webrtc-pion-p2p`, and two for `ws-opus`.
  Nobody has `pareto-1500-1500-end` under that name. Of its 144 cells, 72 are still in the
  matrix since it was trimmed to 249.

What remains:

- Record those three scenario families on `moq-native-relay`, `moq-js-relay`,
  `webrtc-chrome-tuned` and `ws-pcm16`, and the rest of them on `webrtc-pion-p2p` and
  `ws-opus`.
- Record `cellular-deep` on `webrtc-pion-p2p`, and the four MoQ rows' other scenarios again
  on the current pin.
- Record seeds 2 and 3, and confirm the packager emits a valid
  `runs/voice-epoch-1/<run-id>/`. It packaged a complete matrix of synthetic cells and
  refused five broken ones, but it has not packaged a recorded one.
- File upstream issues on `moq-dev/moq` for any genuine MoQ gaps, never hiding
  them by tweaking profiles or adapters. The latest is
  [moq-dev/moq#13636](https://github.com/moq-dev/moq/issues/13636): the JS caller plays
  each reply a round trip late.

A capture takes about 18 s and its grading 5 s more before the next one starts, so one seed is an
hour and a half on a quiet host. On a shared one, contention can void more than half the
captures ([moq-dev/bench#94](https://github.com/moq-dev/bench/issues/94)).

## Hosts

- linux - end-to-end verification includes Linux `netem`/netns WebSocket TCP contenders

## Related

- [moq-dev/bench#9](https://github.com/moq-dev/bench/issues/9) - parent Voice AI harness and contender matrix issue
- [Publish the first Voice run on bench.moq.dev/voice](/quest/m2/voice-site-and-schedule.md) - unblocked once `voice-epoch-1` verification passes
