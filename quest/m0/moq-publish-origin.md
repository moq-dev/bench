# [S] Take MoQ publish origin from the publisher's actual start instant

## Goal

MoQ native and MoQ JS Direct take their origin from the publisher's actual
start instant, so scheduling delay cannot shift it, with the 10 ms check kept.

## Plan

Decided via `/quest-import` triage of
[moq-dev/bench#164](https://github.com/moq-dev/bench/issues/164):

- ✅ Emit the publisher's real file-playback start instant upstream in
  `moq-dev/moq` and consume it in `adapters/moq-native/adapter.py` (shared by
  `moq-native` and `moq-js-direct`), keeping the 10 ms origin check unchanged
  (rejected: widening the 10 ms tolerance, retrying, snapping the origin to the
  frame grid, or adding diagnostics without fixing the origin race).

Implementation steps:

1. Bump the pinned `moq` input in `flake.lock` once
   [moq-dev/moq#13881](https://github.com/moq-dev/moq/issues/13881) lands, and
   switch `start()` in `adapters/moq-native/adapter.py` (shared by
   `adapters/moq-js-direct/run`) to consume the publisher's structured
   file-playback start instant instead of scraping `"subscribed started"` from
   logs. Read and write `origin.json` promptly on playback start, not at
   process exit, because `runner/transport.py` reads `origin.json` live to
   schedule impairment steps.
2. Keep the 10 ms (`STEP * 1000 / RATE`) grid check in `received()`
   (`adapters/moq-native/adapter.py`) unchanged, and report picture count,
   first picture age, and max drift in the `"media timestamps disagree with
   origin.json"` error message.
3. Verify deterministically by injecting a ~15 ms delay between the
   `"subscribed started"` log line and `start` (confirming the old path fails
   the 10 ms check and the new path passes), and checking a ~33 ms delay
   (confirming it no longer silently wraps modulo the 33.3 ms frame period and
   shifts `origin` against MoQ). Run `adapters/moq-native/test_adapter.py` and
   `just check`.

## Waiting

- moq-dev/moq: [moq-dev/moq#13881](https://github.com/moq-dev/moq/issues/13881) is closed and the `moq` pin in `flake.lock` is bumped to a commit containing the fix.

## Hosts

- linux - netns adapter tests run on Linux

## Closes

- [moq-dev/bench#164](https://github.com/moq-dev/bench/issues/164)
