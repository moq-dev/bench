# [S] Lengthen live Voice synthetic replies and keep 1,000 ms step margin

## Goal

On a busy host, live Voice suites still prove that the blackout hit the reply,
with real-run impairment checks, profiles, and thresholds unchanged.

## Plan

Decided via `/quest-import` triage of
[moq-dev/bench#163](https://github.com/moq-dev/bench/issues/163):

- Maintainer: ✅ Lengthen live-suite synthetic replies so blackouts still land
  mid-reply under host delay, and keep unscored live suites at the 1,000 ms
  step-delay limit while real runs tighten to 100 ms under
  `simplify-host-monitor` (rejected: keep shared 100 ms limit in live suites
  too; move blackout calls to nightly/rehearsals; close as duplicate of #64).

Implementation steps:

1. **Lengthen synthetic replies in unscored live Voice suites**:
   - In the 6x TTS suites (`MoqJs.REPLY_S` in
     `adapters/voice-moq-js/test_live.py`, `WebSocket.REPLY_S` in
     `adapters/voice-websocket-tcp/test_live.py`, and `downlink_asset_id` in
     `stamp()` in `adapters/voice-moq-native/test_live.py`), lengthen the
     synthetic reply from 8 s (~1,333 ms to synthesize at `TTS_SPEED = 6`,
     leaving only 167 ms of scheduling margin after `after_ttfa_ms = 500` ms
     before `unsent_share` drops below 50% and 833 ms before synthesis finishes)
     to ~16 s (~2,667 ms synthesis, giving ~833 ms margin before `< 50%` unsent
     and ~2,167 ms before the link goes idle).
   - In the real-time WebRTC suites (`Live.REPLY_S` in `adapters/voice_live.py`,
     inherited by `adapters/voice-webrtc-livekit/test_live.py`,
     `adapters/voice-webrtc-pion/test_live.py`, and
     `adapters/voice-webrtc-chrome/test_adapter.py`), lengthen the synthetic
     reply from 4.5 s (leaving only ~44% of encoded media after the 2 s
     `tts-blackout-2000` window before RTP overhead) to ~8 s (~5.5 s / ~69%
     remaining after the 2 s blackout).
   - Validate the chosen lengths against existing assertions and suite runtime:
     - Check `test_clean` in `adapters/voice-moq-js/test_live.py`, which asserts
       `manifest["agent"]["reply"]["delivered_ms"] < 4000` with `# The 8 s reply
       arrived long before it finished playing.`, and account for the 10 s
       player lookahead in `adapters/voice-moq-js/run` (`LOOKAHEAD_MS = 10_000`):
       a 16 s reply synthesized at 6x gets ~13.3 s ahead of playback, exceeding
       10 s (whereas `voice-moq-native` uses 30 s lookahead and WebSocket has no
       lookahead cap). Verify playout continuity in `MoqJs` and choose a reply
       length that stays within the 10 s lookahead (e.g., ~11–12 s in `MoqJs`,
       giving ~417–500 ms margin before `< 50%` unsent and ~1,333–1,500 ms
       before idle) rather than changing the shipped adapter's `LOOKAHEAD_MS`,
       updating the `delivered_ms` comment/bound to match.
     - Check `test_room_feeds_the_live_canceller` in
       `adapters/voice-webrtc-chrome/test_adapter.py` and `test_aec` in
       `adapters/voice-webrtc-livekit/test_live.py`, which run `aec` with
       `Live.REPLY_S` and `UTTERANCE_S = 6.5` (`far_lead_ms = 1000`), ensuring
       the longer reply still fits the microphone tail margin (or keep
       `Chrome.REPLY_S` shorter since `Chrome` does not run `tts-blackout-*`).
     - Measure total suite runtime impact (especially `MoqJs`, which runs 15
       real-time Chromium calls through the shared four-slot pool) and keep it practical.
2. **Pin unscored live Voice suites to the 1,000 ms step-delay limit**:
   - Keep `runner/netns.py`'s `STEP_LATE_MS` contract unchanged for real runs
     (currently `1000` ms, tightening to `100` ms in
     [simplify-host-monitor](/quest/m0/simplify-host-monitor.md)), and
     explicitly pin `runner.netns.STEP_LATE_MS = 1000` inside the unscored live
     Voice test harness (`Live.capture` in `adapters/voice_live.py` and
     `Live.setUpClass` in `adapters/voice-moq-native/test_live.py`, alongside
     `exclusive=nullcontext, sample=idle_sample`) so both quests land
     independently in either order.
   - Investigate the `impairment step applied off schedule` failure reported on
     `voice-moq-js` in
     [moq-dev/bench#163](https://github.com/moq-dev/bench/issues/163) (where the
     longest single wait was 400 ms): check whether cumulative supervisor stalls
     or the `count <= last_phase_bytes` wait in `runner/voice/network.py` pushed
     `timestamp_ms - scheduled_ms` past 1,000 ms, and verify whether keeping
     `1,000` ms in live suites is sufficient without weakening real-run checks.
3. **Keep real-run impairment checks, profiles, and thresholds unchanged**:
   - Do not weaken `unsent_share`, `verify_impairment`, `profiles/`, or real-run
     `STEP_LATE_MS` checks.
4. **Verify**:
   - Confirm via a unit test that live-suite capture keeps the 1,000 ms
     step-delay limit even if `runner.netns.STEP_LATE_MS` is 100 ms.
   - Run the affected live Voice suites and `just check`.

## Hosts

- linux - live Voice suites require Linux network namespaces

## Closes

- [moq-dev/bench#163](https://github.com/moq-dev/bench/issues/163)

## Related

- [Replace the 400 Hz schedstat profiler in runner/host.py with a 1 Hz monitor](/quest/m0/simplify-host-monitor.md) - tightens real-run `STEP_LATE_MS` to 100 ms while unscored live Voice suites stay at 1,000 ms
- [moq-dev/bench#64](https://github.com/moq-dev/bench/issues/64) - busy-host contention flake on `voice-moq-js`
- [moq-dev/bench#94](https://github.com/moq-dev/bench/issues/94) - keep other work off the benchmark host
