# Vision

Make `bench.moq.dev` the undeniable public truth table for real-time media and Voice AI transports—and the fastest truth serum for `moq-dev/moq` and `kodecs`.

Transport debates drown in closed-source scorecards, clean-Wi-Fi demos, and WebRTC victory laps. The absurd goal: end transport religion with one-command repros and playable A/V receipts that survive hostile WebRTC, SFU, and broadcast scrutiny—even when they embarrass MoQ.

## North-Star Bets

- **Kill "one transport per latency."** Break the WebRTC-vs-WebSockets-vs-HLS silos. Map the full latency-vs-quality frontier—calls, Voice AI, ~1 s game streaming, screen sharing, live—once decoupled `(min, max)` bounds land upstream.
- **Shatter the Voice AI false binary.** Destroy "WebSockets HoL-block on TCP, therefore WebRTC." WebRTC's human-clock design drops audio past ~30 ms and forces "sorry, you broke up" retries on an AI that hears and speaks faster than real time. Test whether bounded QUIC retransmits, faster-than-real-time TTS bursts, track-swap barge-in (`STFU`), 1-RTT connect, and NAT/IP migration beat both TCP and WebRTC on WER, entity accuracy, and wait time.
- **Move onto MoQ's home turf.** Epoch 1 meets WebRTC on 1:1 and SFU ground. Epoch 2+ consolidates head-to-head protocol benchmarks here: 1-to-many broadcast and relay fan-out vs. LL-HLS, HLS, WHEP, and SFUs; `QMux` WebSocket fallback; heterogeneous viewers; competing TCP cross-traffic; and JS bundle size.
- **Weaponize honesty.** Never hide where incumbents win today (Chrome AEC3, mature 1:1 DSP). Publish the losses, fix every gap upstream (`moq`, `web-transport`, `kodecs`—Wasm AEC, `Client::rebind`, pure-Rust H.264), and let trends show MoQ pass `libwebrtc`.
- **Playable receipts and rival PRs.** No blog post survives a side-by-side MP4 or `conversation.wav`. Make it trivial for WebRTC, LiveKit, mediasoup, Pion, and `hls.js` maintainers to repro any cell and PR better tuning—heads a fairer index, tails a real MoQ bug.

## Two Loops, Not a Museum

- **Public scoreboard (`bench.moq.dev`).** Lean sweeps, immutable epochs, neutral frontiers, and agent-readable summaries (`summary.json`, `results.md`).
- **Fast daily loop.** A ~5-minute single-seed subset giving `moq`, `web-transport`, and `kodecs` PRs same-day signal.

## Anti-Goals

- **No subjective verdicts.** Raw stats and paired frontiers only—no composite scores or winners without human studies.
- **No pre-launch perfectionism.** Ship measured runs before museum UI, extra metrics/models, or speculative multi-epoch shims.
- **No bespoke media engines.** Keep adapters paper-thin over shipped CLIs/SDKs; no DIY video stacks for transport-only libs, and retire `voice-moq-native` upstream.
- **No flattery or held launches.** Never weaken gates, cherry-pick profiles, or stall sweeps to hide MoQ bugs.
- **No bloated matrices or flaky cloud deps.** Every scenario isolates one failure mode. Keep CI local and deterministic—no Pipecat, cloud APIs, SIP gateways, or physical cellular fleets.
