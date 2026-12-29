# [S] Retire MoQ JS voice flush workaround and WebCodecs prototype monkey-patches

## Goal

Eliminate the already-unblocked JS adapter workarounds in
`adapters/voice-moq-js/` and `adapters/moq-js-relay/` so they comply with
`AGENTS.md` Rule 8 without waiting on later `0.23.x` upstream work: replace
manual `hush()` silence-padding and `EncodedAudioChunk.prototype.copyTo`
sniffing with `@moq/publish`'s already-pinned `Audio.Encoder.flush()`, delete
all `VideoEncoder`/`VideoDecoder`/`AudioEncoder`/`AudioDecoder` `.prototype`
monkey-patches in favor of runtime stats and constructor checks, and add an
anti-regression lint test banning `.prototype[` patching under `adapters/`.

## Plan

Decided 2026-12-28 (maintainer, `/quest-plan` in PR `#258`; split during
`/quest-plan` parallel-unblocking audit):

- ✅ Split the already-unblocked JS cleanup out of the former monolithic
  `retire-moq-adapter-hacks.md` quest because:
  1. `@moq/publish`'s `Audio.Encoder.flush()` already landed in
     [moq-dev/moq#13955](https://github.com/moq-dev/moq/pull/13955) and is
     already present in the pinned `flake.lock` `moq` revision (`df49b28c`).
  2. Upstream [moq-dev/moq#13805](https://github.com/moq-dev/moq/issues/13805)
     explicitly dropped WebCodecs codec backend name stats (WebCodecs does not
     expose implementation names), so waiting on `#13805` to remove `.prototype`
     wrappers would block indefinitely on work upstream is not shipping.
  (Rejected: keep `flush()` and `.prototype` removal blocked behind `#14879`
  and `#13805`'s `0.23.x` PCM tap / headless audio quests.)

Implementation steps:

- **Replace `hush()` and `EncodedAudioChunk.prototype.copyTo` in
  `adapters/voice-moq-js/page.js`**:
  - Replace the manual silence-padding loop (`HUSH_MS`, `hush()`) and
    `observe(EncodedAudioChunk, "copyTo")` with `@moq/publish`'s
    `await encoder.flush()` before `broadcast.close()`.
  - Preserve the existing cold-connect / outage invariant: when
    `!encoder.out.active.peek()` (e.g., on `cold` connect or during a link
    blackout/reconnect when no subscriber is attached yet), wait for the
    subscriber to attach (`until(encoder.out.active, Boolean)`) before calling
    `broadcast.close()` so a turn is never closed before the agent reads it.
  - Verify the flush preserves the final word on connected and recovered
    calls. For Epoch 4 `nat-rebind` non-recovery, let the existing stop signal
    end the subscriber wait and preserve the measured outage, including a
    reply with zero decoded frames.
- **Delete all `.prototype` monkey-patches across MoQ JS adapters**:
  - `adapters/moq-js-relay/page.js`: remove `observe()` prototype wrappers on
    `VideoEncoder.prototype.encode`, `VideoDecoder.prototype.decode`, and
    `AudioDecoder.prototype.decode`. Verify at runtime that native browser
    WebCodecs constructors are present (unpolyfilled) and that
    `Publish.{Video,Audio}.Encoder.out.stats.peek()` and
    `player.{video,audio}.out.stats.peek()` report positive encoded/decoded
    frame and byte counts, emitting the same `"WebCodecs VideoEncoder"`,
    `"WebCodecs VideoDecoder"`, and `"WebCodecs AudioDecoder"` manifest values
    with zero schema change.
  - `adapters/voice-moq-js/page.js`: remove `observe()` prototype wrappers on
    `AudioEncoder.prototype.encode` and `AudioDecoder.prototype.decode`,
    verifying runtime execution via `encoder.out.stats.peek()` and
    `player.audio.out.stats.peek()` (positive frame counts for media actually
    sent or received) alongside native WebCodecs constructor checks, emitting `"WebCodecs AudioEncoder"` and
    `"WebCodecs AudioDecoder"`.
  - `adapters/voice-moq-js/agent.ts`: remove `backend()` prototype wrappers on
    `globalThis.AudioEncoder.prototype.encode` and
    `globalThis.AudioDecoder.prototype.decode`; `agent.ts` directly constructs
    and drives the `libav.js`-polyfilled `AudioEncoder` and `AudioDecoder` and
    already counts `spoken.frames > 0` and `heard.blocks.length > 0`, so verify
    those live counts directly when reporting `"libav.js AudioEncoder"` and
    `"libav.js AudioDecoder"`.
- **Add an anti-regression lint check**:
  - Extend `adapters/` unit tests (matching `adapters/test_shipping_chromium.py`)
    to fail if any adapter source file reintroduces `.prototype[` or
    `.prototype.` monkey-patching (`AGENTS.md` Rule 8).
  - Register any new test file/task in `quest.toml` (`test_cache.py`).
- **Validation**:
  - Run `python3 -m unittest discover -v -s adapters/moq-js-relay`,
    `python3 -m unittest discover -v -s adapters/voice-moq-js`, `just check`,
    and `just ci` on Linux.

## Hosts

- linux - live Chromium and Bun `moq-js-relay` / `voice-moq-js` tests run on Linux

## Related

- [Retire MoQ RUST_LOG regex scrapers onto structured CLI and relay telemetry](/quest/m4/retire-moq-rust-log-scraping.md) - sibling `#14879`-gated Rust telemetry cleanup
- [Retire Symbol.for("@moq/watch/rendered") onto @moq/watch public PCM tap](/quest/m3/retire-moq-watch-rendered-symbol.md) - sibling `#13805`-gated JS private-symbol cleanup
- [Simplify adapters/voice-moq-js/agent.ts onto headless Node/Bun @moq audio API](/quest/m3/simplify-voice-moq-js-agent-headless.md) - sibling `0.23.x` headless JS agent simplification
- [Verify voice-moq-js reliability after memory fixes](/quest/m3/fix-voice-moq-js-memory-and-flakes.md) - touches `adapters/voice-moq-js/`
