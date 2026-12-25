# [M] Fix Voice null-EoT on dropped endings, in-band WebRTC signaling, and adapter timing/contract parity

## Goal

Fix four Voice measurement biases before `voice-epoch-1` locks: prevent dropped
utterance endings from reporting misleadingly fast `end_of_turn_ms`, route
WebRTC Voice signaling across the impaired `veth` like MoQ and WebSocket, remove
LiveKit's `cold-connect` WAV-fetch head start and Chromium/LiveKit's +10 ms TTS
`burst_origin_ms` penalty, and remove Pion's adapter-local queue cap so its
uncapped latency contract is truthful.

## Plan

Decided 2026-12-25 (maintainer, `/quest-plan`):

- ✅ Report `uplink.end_of_turn_ms` as `null` when the final 200 ms of active
  reference speech is unreceived, and add `uplink.trailing_lost_ms` paired
  beside it so dropped utterance endings never plot at ~60 ms on Pareto charts
  (rejected: keep `end_of_turn_ms` as last-matched latency plus
  `trailing_lost_ms`; measure to protocol FIN/drain).
- ✅ Route WebRTC Voice signaling (`voice-webrtc-chrome`,
  `voice-webrtc-livekit`, `voice-webrtc-pion`) over the impaired `veth`
  (TCP/WS) uniformly so `cold-connect` and `nat-rebind` include real signaling
  round trips and reconnects without violating adapter scenario blindness
  (`AGENTS.md` Rule 4), while keeping each stack's native pre-connect buffering
  behavior as a real transport difference (rejected: standardize pre-connect
  buffering across all rows; keep signaling off-link).
- ✅ Pre-fetch `speech` WAV before `join()` in `voice-webrtc-livekit`, align
  Chrome and LiveKit TTS `burst_origin_ms` to the second 10 ms half-frame
  (`at == 480`, when the first complete 20 ms chunk exists), and delete the
  adapter-local `limit` packet dropper from
  `adapters/voice-webrtc-pion/playout.go` while unifying
  `runner/voice/contract.py`'s `_UNCAPPED` with `UNBUDGETED` so
  `webrtc-pion-p2p` genuinely enforces no skip ceiling and reports
  `max_latency_ms: null` (`AGENTS.md` Rules 1, 3, 8). Keep the shipped
  `MAX_WAIT_MS = 2` rule in `grader/audio.py:unbroken()` untouched so audible
  `>= 2 ms` gaps on bufferless stacks stay aligned with
  `perceptual-audio-and-aecmos-graders.md` and A/V grading stays unaffected
  (delegated maintainer decision).

Implementation steps:

1. **Null `uplink.end_of_turn_ms` on dropped endings + `uplink.trailing_lost_ms`**:
   - In `grader/voice/score.py`, compute the end of active reference speech
     from `active` and determine whether the trailing 200 ms of active speech
     contains matched speech through the end of the turn. Emit
     `uplink.trailing_lost_ms` (milliseconds of unreceived active speech after
     the last matched active step, `0.0` when the final active speech arrived).
   - When `uplink.trailing_lost_ms >= 200.0` (or no active speech matched),
     set `uplink.end_of_turn_ms = None` so truncated turns never report low
     end-of-turn latency.
   - Bump Voice `SCHEMA_VERSION` (+1 over `main`, keeping prior versions in
     `SUPPORTED_SCHEMA_VERSIONS`) in `grader/voice/report.py` and
     `profiles/voice-epoch-1/policy.toml`, and propagate
     `uplink.trailing_lost_ms` through `publish/voice.py`, `publish/voice.json`
     (paired beside `uplink.end_of_turn_ms`), `publish/synthetic_voice.py`,
     `site/src/lib/data.ts`, and `site/src/lib/voice/run.ts`.

2. **Route WebRTC Voice signaling over the impaired `veth`**:
   - Route signaling uniformly across the impaired `veth` (`10.231.0.1` ↔
     `10.231.0.2`, and `10.231.0.3` after NAT rebind) with zero scenario
     branching:
     - `adapters/voice-webrtc-livekit/session.mjs`: bind `livekit-server` to
       `config.bind_ip` (alongside `127.0.0.1` for the local agent) and connect
       the caller to `ws://${config.remote_ip}:${port}`, deleting the
       off-link `signal.sock` Unix-socket relay.
     - `adapters/voice-webrtc-chrome/session.mjs`: replace `control_dir` file
       signaling with a lightweight HTTP/WS signaling server bound on the
       agent's `config.bind_ip` that the caller reaches over `config.remote_ip`
       (re-dialing cleanly on ICE restart after `nat-rebind`).
     - `adapters/voice-webrtc-pion/main.go`: replace the `signal.sock` Unix
       socket with a TCP/HTTP signaling listener bound on `config.bind_ip`
       dialed from the caller over `config.remote_ip` (re-dialing cleanly on
       address rotation).
   - Keep `control_dir` strictly for out-of-band test-harness coordination
     (port discovery and manifest/event handoff), never for SDP/ICE signaling.
   - Remove the stale off-link WebRTC signaling disclosure note from
     `publish/voice.json`.

3. **Fix LiveKit `cold-connect` fetch race, Chrome/LiveKit TTS origin, and Pion contract**:
   - In `adapters/voice-webrtc-livekit/page.mjs` and `session.mjs`, pre-fetch
     the `speech` WAV buffer before `join()` runs so `speak()` starts
     immediately without a 10–30 ms HTTP fetch delay during `cold-connect`.
   - In `adapters/voice-webrtc-chrome/track.mjs` and
     `adapters/voice-webrtc-livekit/page.mjs`, stamp each 20 ms synthesized
     chunk's handoff / `burst_origin_ms` on the second 10 ms half-frame
     (`at === 480` / `speech.sent === 2 * STEP`, when the full 20 ms chunk is
     complete rather than 10 ms early on the first half), removing the +10 ms
     `downlink.ttfa_ms` bias on Chrome and LiveKit rows and updating
     `adapters/voice-webrtc-chrome/track.test.mjs`.
   - In `runner/voice/contract.py`, derive `_UNCAPPED` directly from
     `runner/voice/matrix.py:UNBUDGETED` (single source of truth, bringing
     `webrtc-pion-p2p` into `_UNCAPPED`) and scope the `buffer_wait_ms` check
     to browser WebRTC rows
     (`expected.transport == "webrtc-udp" and expected.presentation == "browser"`).
   - Delete the adapter-local `limit` packet-dropping cap from
     `adapters/voice-webrtc-pion/playout.go` (keeping Pion truly uncapped per
     `AGENTS.md` Rules 1, 3, and 8), update `adapters/voice-webrtc-pion/main.go`
     to report `"max_latency_ms": null`, and update `publish/voice.json`'s Pion
     budget note to reflect that Pion has no skip ceiling or queue cap.

4. **Verify**:
   - Add unit tests in `grader/test_voice.py` (dropped trailing 200 ms ->
     `end_of_turn_ms: None` + exact `trailing_lost_ms`, intact ending -> valid
     `end_of_turn_ms` + `trailing_lost_ms == 0`),
     `adapters/voice-webrtc-chrome/track.test.mjs`,
     `adapters/voice-webrtc-pion/playout_test.go` (verifying no queue-cap drops
     on bursts), `runner/test_voice.py` (Pion uncapped `max_latency_ms: None`
     contract), and live `cold-connect` / `nat-rebind` smoke tests for Chrome,
     LiveKit, and Pion verifying signaling crosses the impaired `veth`.
   - Run `just check` and `just ci`.

## Hosts

- linux - two-netns Voice adapter and contract tests run on Linux

## Related

- [Rehearse the full voice-epoch-1 matrix on the runner](/quest/m2/voice-harness/epoch-1-verify.md) - exercises Voice schema + in-band signaling before launch
- [Publish the first Voice run on bench.moq.dev/voice](/quest/m2/voice-site-and-schedule.md) - gated on these Voice bias fixes
- [Add p99 latency, post-step recovery metrics, and A/V link-rate series](/quest/m0/p99-recovery-and-link-series.md) - parallel Voice schema update; whichever lands second bumps Voice `SCHEMA_VERSION` +1 over `main`
- [Add zero-human perceptual audio, artifact, and AECMOS-48k graders](/quest/m0/perceptual-audio-and-aecmos-graders.md) - parallel Voice schema update; both preserve `grader/audio.py:MAX_WAIT_MS = 2`
- [Plot real per-seed trade-off points, coverage annotations, and partial-outage markers](/quest/m1/bias-honest-tradeoff-charts.md) - renders explicit null-EoT markers using `uplink.trailing_lost_ms`
