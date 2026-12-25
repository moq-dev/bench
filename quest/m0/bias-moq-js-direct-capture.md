# [M] Tap MoQ JS A/V directly at canvas/AudioWorklet and tighten SpeakerClock

## Goal

Eliminate MoQ JS A/V's synthetic `<canvas> → MediaStreamTrackGenerator → <video>`
and `MediaStreamAudioDestinationNode` capture hops, remove `composited()`'s
page-fed `late` stall-subtraction heuristic, and unify MoQ JS A/V and Voice onto
one tightened `SpeakerClock` (20 ms jump threshold, matching one Opus frame and
staying strictly above Chromium's 10 ms audio callback quantum).

## Plan

Decided 2026-12-25 (maintainer, `/quest-plan`):

- ✅ Tap MoQ JS A/V (`moq-js-relay` and `moq-js-direct`, which shares
  `adapters/moq-js-relay/page.js`) directly at `<canvas>` rAF (`+ 1 * refresh_ms`
  scanout) and `AudioWorklet` paired with `AudioContext.getOutputTimestamp()`
  via a shared `SpeakerClock` tightened from `50 ms` to `20 ms` (one Opus
  frame, strictly above Chromium's 10 ms audio callback quantum so ordinary
  scheduling jitter never falsely trips `runner/voice/contract.py:124`'s
  `speaker_withdrawn_ms != 0` void gate), deleting the synthetic
  `<video>`/`MediaStreamAudioDestinationNode` double-hop and `composited()`'s
  page-fed `late` subtraction heuristic (rejected: keep the `media.mjs` bridge
  and only fix `composited()`; keep MoQ JS A/V unchanged; tighten to `<= 5 ms`,
  which would falsely void runs on 10 ms callback quantization).

Implementation steps:

1. **Extract and tighten shared `SpeakerClock`**:
   - Move `SpeakerClock` from `adapters/voice-moq-js/speaker.mjs` into a shared
     browser module (e.g. `adapters/chromium/speaker.mjs`), keeping
     `adapters/voice-moq-js` importing it directly (and updating its build/bundle
     config and unit tests).
   - Tighten `SpeakerClock`'s drift/discontinuity threshold from `50 ms` to
     `20 ms` (one Opus frame, strictly above Chromium's 10 ms audio callback
     quantum). This catches `> 20 ms` speaker slips that `50 ms` previously
     absorbed while preventing ordinary 10–15 ms audio-thread quantization
     bounces from falsely triggering `speaker_withdrawn_ms > 0` and voiding
     captures under `runner/voice/contract.py:124`. Keep the strict
     `speaker_withdrawn_ms == 0` void gate in `runner/voice/contract.py` and
     enforce the same check for MoQ JS A/V in `runner/transport.py` /
     `runner/presentation.py`.
   - Add unit tests covering ordinary 10 ms callback quantization (zero false
     withdrawals) vs `> 20 ms` stall detection across both Voice and A/V
     callers.

2. **Tap MoQ JS A/V directly without synthetic MediaStream bridges**:
   - In `adapters/moq-js-relay/page.js` (also used by `adapters/moq-js-direct`),
     remove the `MediaStreamTrackGenerator` → `<video>` double-hop and
     `MediaStreamAudioDestinationNode` bridge:
     - **Video**: capture the decoded frame directly on
       `player.renderer.painted`, stamping presentation on the next
       `requestAnimationFrame` callback plus one measured display scanout
       interval (`scanout()` / `1 * refresh_ms` via `adapters/chromium/media.mjs`,
       matching `runner/presentation.py`'s contract and recording the decoded
       `width`/`height` and `presentation` proof without re-encoding or
       double-compositing through a hidden `<video>` element).
     - **Audio**: attach a lightweight `AudioWorklet` tap directly to
       `player.audio.out.root` and timestamp each rendered quantum with the
       shared tightened `SpeakerClock` driven by
       `speaker.context.getOutputTimestamp()`, removing the
       `MediaStreamAudioDestinationNode` + `MediaStreamTrackProcessor` hop and
       its extra buffer/resampling latency.
   - Keep `adapters/moq-js-relay/browser.py` and `runner/presentation.py`
     verifying live display refresh cadence and scanout attribution uniformly
     across all browser rows (`AGENTS.md` Rule 3).

3. **Delete `composited()`'s page-fed `late` subtraction heuristic**:
   - In `adapters/chromium/media.mjs:composited()`, remove the heuristic that
     subtracts arbitrary page-fed `late` callback delay (which currently strips
     real main-thread/decode stalls out of `capture_ms`), keeping clean
     `requestVideoFrameCallback` composited-frame timing (`expectedDisplayTime` /
     `presentationTime` + scanout verification) for WebRTC `<video>` rows.
   - Update `adapters/chromium/media.test.mjs` and `adapters/chromium/README.md`
     to reflect the simplified, non-subtracting contract.

4. **Verify**:
   - Run unit tests in `adapters/chromium/media.test.mjs`,
     `adapters/voice-moq-js/speaker.test.mjs` (or shared `speaker.test.mjs`),
     `runner/test_presentation.py`, and live `moq-js-relay` / `moq-js-direct` /
     `voice-moq-js` smoke captures under Clean to confirm presentation checks
     and zero extra latency overhead.
   - Run `just check` and `just ci`.

## Hosts

- linux - Chromium headless presentation and MoQ JS adapter tests run on Linux

## Related

- [Publish the first A/V run and launch bench.moq.dev](/quest/m1/site-and-schedule.md) - gated on accurate MoQ JS A/V presentation timing
- [Rehearse the full voice-epoch-1 matrix on the runner](/quest/m2/voice-harness/epoch-1-verify.md) - exercises tightened `SpeakerClock` on Voice MoQ JS rows
- [Publish the first Voice run on bench.moq.dev/voice](/quest/m2/voice-site-and-schedule.md) - gated on tightened `SpeakerClock`
- [Eliminate supervisor fork stalls and adapter timing/port races](/quest/m0/deterministic-supervisors-and-adapter-races.md) - also updates `adapters/chromium/media.mjs` (`refreshInterval()` median)
