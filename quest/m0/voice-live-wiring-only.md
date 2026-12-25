# [S] Keep live Voice suites focused on wiring, evidence, and impairment

## Goal

Live Voice suites check wiring, evidence, and impairment on every push, while
speech quality is judged only by the runner's gates.

## Plan

- Maintainer: ✅ Drop speech-coverage and underrun floors from per-push live Voice suites; keep wiring, evidence, and impairment checks on every push and rely on runner Clean gates in rehearsals and real runs for speech quality (rejected: move floors to nightly tier; keep floors with quest gate core reservation; close both).

Precedent: [moq-dev/bench#144](https://github.com/moq-dev/bench/pull/144) (`ed3ea59`)
removed transport-quality assertions from the A/V live build test so per-push
checks verify wiring and evidence without flaking on busy hosts. Even on an idle
host, speech-coverage floors in live Voice tests are unsustainable: after a 2 s
blackout, MoQ JS Direct lost speech in 1 of 28 calls (upstream
[moq-dev/web-transport#707](https://github.com/moq-dev/web-transport/issues/707)
closed as not planned), and `test_rebind_reconnects` had <1% margin.

Remove speech-coverage, underrun, skip, and host-sensitive playout-jitter floors
across all per-push live Voice suites while keeping wiring, netem enforcement,
negotiated codecs/features, impairment profile application, reconnect/rebind
transitions, causal handshake/AEC ordering, and non-empty matched audio evidence:

- `adapters/voice-moq-js/test_live.py`:
  - `test_clean`: drop `coverage(evidence[way]) >= POLICY["min_speech_coverage_pct"]`;
    require non-empty matched audio on both ways (`up`, `down`) and keep netem
    byte proof, `dials == [True]`, single `peer_history`, burst delivery
    (`delivered_ms < 4000`), and `agent.moq-relay` version checks.
  - `test_max_latency_trades_loss_for_delay`: drop `coverage(lost["up"]) < 90`,
    `coverage(late["up"]) >= 98`, `loose["agent"]["gaps"] == []`, and the
    single-slot `late["up"][-10] > lost["up"][-10] + 500` index (which fails if
    one 10 ms slot is `None`); keep `max_latency_ms` wiring (`[150, 3000]`),
    non-empty matched uplink audio on both cells, and tight past-budget gap
    recording (`sum(gap["ms"] for gap in tight["agent"]["gaps"]) > 1000`).
  - `test_lookahead_outlasts_a_short_downlink_blackout`: drop
    `coverage(evidence["down"]) >= 98`, `max(heard) - min(heard) < 50`, and
    `manifest["playout"]["underruns"] == 0`; keep `report["unsent_share"] >= 0.5`
    and non-empty downlink matches.
  - `test_a_long_downlink_blackout_loses_no_speech`: drop
    `coverage(evidence["down"]) >= 98`; keep `phase_evidence` blackout duration
    (`>= 1900`), `report["unsent_share"] >= 0.5`, and non-empty downlink matches.
  - `test_rebind_reconnects`: drop `coverage(evidence["up"][-30:]) > 90`,
    `coverage(evidence["down"]) >= 98`, and the `max(heard) < 1000` ceiling;
    keep `rebinds == 1`, `peer_history` and `hop_history` transitions across
    `10.231.0.1` and `10.231.0.3`, `sessions >= 2`, non-empty post-rotation
    uplink matches (`evidence["up"][-30:]`), and non-empty downlink matches with
    `min(heard) > 0` (clock continuity).
  - `test_cold_connect_pays_the_handshake`: drop `coverage(evidence["up"][first:]) >= 98`;
    keep `connect_ms >= 2 * rtt_ms` and causal ordering (`first * 10 + evidence["up"][first] > connect_ms`).
  - Keep `test_echo_loop` intact and delete the unused `coverage()` helper.
- `adapters/voice-moq-native/test_live.py`:
  - `test_clean`: drop `heard[way] >= POLICY["min_speech_coverage_pct"]`; assert
    `heard[way] > 0` and keep netem byte proof, `("quic", "opus")`, `topology`,
    `moq-relay` version presence/absence, and single `peer_history`.
  - `test_burst_plays_through_a_blackout`: drop
    `heard["down"] >= POLICY["min_speech_coverage_pct"]` and
    `(manifest["skips"], manifest["trimmed_ms"]) == (0, 0)`; keep
    `report["unsent_share"] >= 0.5` and `heard["down"] > 0`.
  - `test_max_latency_trades_speech_for_delay`: drop `lost[hop] < 90` and
    `kept[hop] >= POLICY["min_speech_coverage_pct"]`; verify `max_latency_ms`
    wiring (`150` vs `3000`) and `heard["up"] > 0` on both cells.
  - `test_cold_connect`: drop `heard["up"] > 85`; keep `manifest["connects"] == 1`
    and `heard["up"] > 0`.
  - `test_rebind_reconnects`: drop `heard["up"] >= POLICY["min_speech_coverage_pct"]`;
    keep `rebinds == 1`, `peer_history` (`10.231.0.1:` -> `10.231.0.3:`),
    `hop.local == second`, and `heard["up"] > 0`.
- `adapters/voice_live.py`, `adapters/voice-webrtc-livekit/test_live.py`, and
  `adapters/voice-webrtc-pion/test_live.py`:
  - In `adapters/voice_live.py`, drop `self.coverage(folder, "downlink") >= POLICY["min_speech_coverage_pct"]`
    from `assert_rebound` (keeping `rebinds == 1`, `peer_history`, `hop.local`,
    and non-empty matched downlink audio via `track()`). In `track()`, keep
    non-empty `matched` and `min(matched) > 0` (clock alignment) and drop the
    `max(matched) < 2000` ceiling. Remove `coverage()` and its unused
    `_active_steps`/`_activity`/`_speech_coverage` imports once unused.
  - In `adapters/voice-webrtc-livekit/test_live.py` (`test_clean_cold_and_rebind`,
    `test_aec`) and `adapters/voice-webrtc-pion/test_live.py`
    (`test_clean_cold_and_rebind`), replace `self.coverage(...) >= POLICY["min_speech_coverage_pct"]`
    with non-empty matched audio checks via `track()`, keeping all manifest,
    `sdp_features`, `presentation`, `aec_mode`, `assert_cold`, `assert_rebound`,
    `reconnects`/`ice_restarts`, and `assert_interrupted` assertions.
- `adapters/voice-websocket-tcp/test_live.py`:
  - Drop `self.coverage(...) >= POLICY["min_speech_coverage_pct"]` in `test_clean`,
    `self.coverage(...) >= 95` in `test_blackout_stalls_without_loss` and
    `test_downlink_blackout_hits_the_reply`, and `self.coverage(latency["up"][-50:]) > 95`
    in `test_rebind_reconnects`; replace with non-empty matched audio checks
    (including in `latency["up"][-50:]` after rebind) and keep netem byte proof,
    TCP/TLS/codec/bitrate/handshake, stall-duration, `unsent_share`,
    `tcp.retransmits`, and rebind assertions. Delete the unused `coverage()` helper.
- `adapters/voice-webrtc-chrome/test_adapter.py`:
  - Drop `covered > 0.8` in `test_stock_row_crosses_the_impaired_link` and
    `test_room_feeds_the_live_canceller`; require non-empty `heard` instead.
    Keep `sdp_features`, `jitter_buffer_target_ms`, `presentation`, `connect_ms`,
    `min(heard) > 40`, the upper bound `covered < 1 - 80 / 2000` (proves the
    caller talked during ICE; contention only lowers `covered`), `aec_mode`,
    `room.loop_error`, `render_tap`, `AEC_KEYS`, `far_lead_ms` onset alignment,
    and microphone duration margin.
- `runner/test_voice.py` and runner Clean gates:
  - Keep `blame_host` and `judged` in `runner/test_voice.py` to diagnose host
    contention on remaining non-floor checks (`verify_synthesis`,
    `speaker_withdrawn_ms`, `verify_impairment`, AEC timing).
  - Leave `runner/voice/bundle.py`'s `clean()` gate (`POLICY["min_speech_coverage_pct"]`)
    and its unit tests in `runner/test_voice.py` untouched; speech quality
    continues to be enforced there in rehearsals and real runs.

## Hosts

- linux - live Voice suites require Linux network namespaces and `tc netem`

## Closes

- [moq-dev/bench#61](https://github.com/moq-dev/bench/issues/61)
- [moq-dev/bench#64](https://github.com/moq-dev/bench/issues/64)
