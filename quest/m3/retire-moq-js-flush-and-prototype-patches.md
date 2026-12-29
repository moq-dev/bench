# [S] Retire MoQ JS voice flush workaround and WebCodecs prototype monkey-patches

## Goal

Eliminate the already-unblocked JS adapter workarounds in
`adapters/voice-moq-js/` and `adapters/moq-js-relay/` so they comply with
`AGENTS.md` Rule 8 without waiting on later `0.23.x` upstream work: replace
manual `hush()` silence-padding and `EncodedAudioChunk.prototype.copyTo`
sniffing with `@moq/publish`'s already-pinned `Audio.Encoder.flush()`, delete
all `VideoEncoder`/`VideoDecoder`/`AudioEncoder`/`AudioDecoder` `.prototype`
monkey-patches in favor of runtime stats and constructor checks, and tighten
the Rule 8 prototype-assignment lint check under `adapters/`.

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
    `observe(EncodedAudioChunk, "copyTo")` with the ordered sequence
    `await until(encoder.out.active, Boolean)`, `await encoder.flush()`, then
    `broadcast.close()`. `flush()` must run after a subscriber is attached so
    retained speech is encoded before the broadcast closes.
  - Verify the flush preserves the final word on connected and recovered
    calls. For Epoch 4 `nat-rebind` non-recovery, let the existing stop signal
    end the subscriber wait and preserve the measured outage, including a
    reply with zero decoded frames.
- **Delete all `.prototype` monkey-patches across MoQ JS adapters**:
  - `adapters/moq-js-relay/page.js`: remove `observe()` prototype wrappers on
    `VideoEncoder.prototype.encode`, `VideoDecoder.prototype.decode`, and
    `AudioDecoder.prototype.decode`. Check native WebCodecs constructors.
    Require encoder output on at least one video rung (others may be idle)
    and decoded video frames from `player.video.out.stats.peek()`. Verify
    audio decoding from captured PCM attributable to playout via
    `output.listen(speaker)` and `output.stop()`. Exclude padding and
    synthetic silence. Preserve the existing manifest values and schema.
  - `adapters/voice-moq-js/page.js`: remove the audio prototype wrappers.
    Check native WebCodecs constructors, sent frames from
    `encoder.out.stats.peek()` and decoded PCM from the speaker tap with
    playout timestamps. In both browser adapters, `player.audio.out.stats`
    counts received encoded frames. Test that packet arrival alone cannot
    establish decoding.
  - `adapters/voice-moq-js/agent.ts`: replace `backend()` wrappers with
    runtime checks of the libav.js constructors and actual codec output.
    Verify `heard.blocks` for received audio and `spoken.frames` for a
    completed reply. If `heard.timed_out`, preserve partial prompt PCM,
    signal abort and write the result with an empty reply even if `reply()`
    never ran. Skip decoder output checks only when nothing arrived.
    On both ends, identify unused backends from the runtime implementation
    selected for the call without claiming any frames were processed.
- **Update the shared integrity lint**:
  - Delete the `rule8-prototype` entries for `adapters/moq-js-relay/page.js`,
    `adapters/voice-moq-js/page.js`, and `adapters/voice-moq-js/agent.ts` from
    `adapters/integrity_allowlist.json` (from
    [Add PR-tier static linter for AGENTS.md Rules 3 and 8](/quest/m3/static-adapter-integrity-lint.md));
    if that shared linter has not landed yet, add a focused prototype-assignment
    lint check in `adapters/` unit tests instead (and register it in
    `quest.toml`).
- **Validation**:
  - Run `python3 -m unittest discover -v -s adapters/moq-js-relay`,
    `python3 -m unittest discover -v -s adapters/voice-moq-js`, `just check`,
    and `just ci` on Linux.

## Required

- [Publish the first A/V run and launch bench.moq.dev](/quest/m1/site-and-schedule.md) - keeps the published A/V path frozen until launch
- [Voice Epoch 4: shipped-stack nat-rebind non-recovery with live netem coverage](/quest/m3/voice-epoch-4-nat-rebind.md) - preserves the stop and timeout evidence contract this cleanup consumes

## Hosts

- linux - live Chromium and Bun `moq-js-relay` / `voice-moq-js` tests run on Linux

## Related

- [Retire MoQ RUST_LOG regex scrapers onto structured CLI and relay telemetry](/quest/m4/retire-moq-rust-log-scraping.md) - sibling `#14879`-gated Rust telemetry cleanup
- [Retire Symbol.for("@moq/watch/rendered") onto @moq/watch public PCM tap](/quest/m3/retire-moq-watch-rendered-symbol.md) - sibling `#13805`-gated JS private-symbol cleanup
- [Simplify adapters/voice-moq-js/agent.ts onto headless Node/Bun @moq audio API](/quest/m3/simplify-voice-moq-js-agent-headless.md) - sibling `0.23.x` headless JS agent simplification
- [Verify voice-moq-js reliability after memory fixes](/quest/m3/fix-voice-moq-js-memory-and-flakes.md) - touches `adapters/voice-moq-js/`
