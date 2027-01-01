# [S] Fix moq-native duplicate frame on rendition switch

## Goal

Keep `test_rendition_switch`'s strict frame-uniqueness assertion
(`assertEqual(frames, sorted(set(frames)))`) intact while bumping the `moq` Nix
flake pin onto the upstream [moq-dev/moq#15095](https://github.com/moq-dev/moq/issues/15095)
duplicate-frame fix, surfacing failure-only per-frame `metrics.ndjson`
diagnostics in `adapters/moq-native/test_adapter.py`, and verifying repeated
Linux `just ci` (`moq-native`) passes without frame duplicates.

## Plan

Decided 2026-12-31 (orchestrator, `/quest-import` triage of `#343`):

- ✅ Fix the duplicate-frame bug upstream in
  [moq-dev/moq#15095](https://github.com/moq-dev/moq/issues/15095) and bump
  `flake.lock` here while preserving strict frame uniqueness in
  `adapters/moq-native/test_adapter.py:401` (rejected: deduplicating frames in
  `adapters/moq-native/` or loosening `test_rendition_switch`, which would hide
  real playback stutter and violate `AGENTS.md` Rules 1, 4, and 8).
- ✅ Keep this as a standalone `[S]` quest in `m3` rather than folding it into
  [Retire MoQ RUST_LOG regex scrapers onto structured CLI and relay telemetry](/quest/m8/retire-moq-rust-log-scraping.md)
  or
  [Wire MoQ bounded auto delay and add A/V Epoch 2 latency-budget sweeps](/quest/m4/av-epoch-2-latency-budget-sweeps.md)
  so fixing a live `just ci` gate flake on `main` does not wait on unrelated
  `m4` telemetry or Epoch 2 work (rejected: bundle under `m4` quests).
- ✅ Do not close `#343` as a duplicate of `moq-dev/moq#14845`: PR `#14862`
  (`e8083864219a6f62b39f0803d177c755d086f234`) is already in pinned
  `ca4b1d7eafc986e5b1ac1f801701d5adc47f929d`, yet `Frames::select()` still
  allows `Poster(T) + Next(T)` to emit timestamp `T` twice on `moq-dev/moq`
  `main`.

Implementation steps:

1. **Bump `moq` across all locked pins**: update the `moq` flake input in
   `flake.lock` from `ca4b1d7eafc986e5b1ac1f801701d5adc47f929d` to a revision
   closing [moq-dev/moq#15095](https://github.com/moq-dev/moq/issues/15095),
   update the six `moq` git dependencies in
   `adapters/voice-moq-native/Cargo.toml` and `Cargo.lock` to the same revision
   (enforced by `cargo_and_flake_pin_one_moq` in
   `adapters/voice-moq-native/src/main.rs:212-220`), and refresh
   `lockHash`/`outputHash` in `adapters/voice-moq-js/package.nix` if upstream
   `bun.lock` changed. Because upstream `main` is 43+ commits ahead of
   `ca4b1d7e`, verify `just check` and `just ci` pass cleanly including any
   `moq-relay` stats or `moq` CLI changes.
2. **Add failure-only diagnostics in `adapters/moq-native/test_adapter.py`**:
   around line `401` in `test_rendition_switch`, when
   `frames != sorted(set(frames))`, read the capture's `metrics.ndjson` and
   include `index`, `pts`, `wall`, `at`, `width`, and `height` around every
   duplicate frame in the assertion failure message—without altering capture
   behavior or relaxing `self.assertEqual(frames, sorted(set(frames)))`. (This
   diagnostic step has no upstream dependency and may optionally land ahead of
   the `#15095` wait if another flake occurs before the pin bump.)
3. **Verify on Linux**: run at least 10 consecutive Linux runs of
   `test_rendition_switch`
   (`python3 -m unittest discover -v -s adapters/moq-native -p test_adapter.py -k test_rendition_switch`),
   plus `just check` and `just ci`, confirming zero duplicate frames across
   rendition switches.

Evidence and code pointers:

- `adapters/moq-native/test_adapter.py:274-282,290-294,317-327,388-401`
- `adapters/moq-native/adapter.py:249-297`
- `runner/transport.py:422-423`, `grader/grade.py:42`, `grader/y4m.py:92-112`
- `flake.lock` (`ca4b1d7eafc986e5b1ac1f801701d5adc47f929d`)
- Upstream `moq-dev/moq`: `rs/moq-watch/src/video/frames.rs:104-181`,
  `rs/moq-watch/src/video/decode.rs:652-666`,
  `rs/moq-watch/src/video/frames/test.rs:104-110`,
  `rs/moq-cli/src/publish/file.rs:497-521`,
  `rs/moq-cli/src/play/file.rs:380-485`

## Waiting

- moq-dev/moq: wait until [moq-dev/moq#15095](https://github.com/moq-dev/moq/issues/15095) (`moq-watch` duplicate-frame fix for `Poster(T) + Next(T)` and clip-end rendition-switch audit) is closed on `moq-dev/moq` `main`. Check: `#15095` is closed on upstream `main` (bumping `flake.lock` is this quest's first implementation step).

## Hosts

- linux - live two-netns `moq-native` rendition-switch captures run on Linux

## Closes

- [moq-dev/bench#343](https://github.com/moq-dev/bench/issues/343) - moq-native rendition switch occasionally shows a frame twice

## Related

- [Retire MoQ RUST_LOG regex scrapers onto structured CLI and relay telemetry](/quest/m8/retire-moq-rust-log-scraping.md) - sibling upstream-gated `moq` flake bump
- [Wire MoQ bounded auto delay and add A/V Epoch 2 latency-budget sweeps](/quest/m4/av-epoch-2-latency-budget-sweeps.md) - downstream `moq-native` latency-budget work
