# Vision

Make `bench.moq.dev` the undeniable public truth table for real-time media and Voice AI transports—and an automated, continuous truth serum for `moq-dev/moq`, `web-transport`, and `kodecs`.

Transport debates drown in closed-source scorecards, clean-Wi-Fi demos, and WebRTC victory laps. The absurd goal: end transport religion with one-command repros, mathematically verified graders, and playable A/V receipts that survive hostile WebRTC, SFU, and broadcast scrutiny—even when they embarrass MoQ.

## North-Star Bets

- **Kill "one transport per latency."** Break the WebRTC-vs-WebSockets-vs-HLS silos. Map the complete latency-vs-quality frontier—interactive calls, Voice AI, ~1 s game streaming, sharp-text screen sharing, and live broadcast—using MoQ's decoupled `(min, max)` auto-delay bounds side by side against WebRTC, LL-HLS, classic HLS, and WHEP.
- **Shatter the Voice AI false binary.** Destroy "WebSockets HoL-block on TCP, therefore WebRTC." WebRTC's human-clock design drops audio past ~30 ms and forces "sorry, you broke up" retries on an AI that hears and speaks faster than real time. Test whether bounded QUIC retransmits, faster-than-real-time TTS bursts, competing-TCP bufferbloat resilience, track-swap barge-in (`STFU`), 1-RTT connect, and NAT/IP migration beat both TCP and WebRTC on WER, entity accuracy, and wait time.
- **Dominate MoQ's home turf—not just 1:1 calls.** Meet WebRTC on 1:1 and SFU ground, then push hard into MoQ's structural advantages: 1-to-many relay fan-out and CPU/RAM/tail-latency scaling (10 → 1,000 heterogeneous viewers) vs. SFUs, WHEP, LL-HLS, and HLS; `QMux` WebSocket fallback; competing TCP cross-traffic; and consumer JS bundle size.
- **Outgrow single-clip toy benchmarks.** Hostile reviewers will rightly dismiss one looped 10 s talking-head clip and one English sentence. Graduate to multi-content deterministic corpora (high-motion gaming, sharp-text screen share, native 30/60 fps, multi-speaker/accent Voice) and deterministic real-world cellular/Wi-Fi packet-trace replays alongside clean isolating step/blackout profiles.
- **Weaponize honesty and rival PRs.** Never hide where incumbents win today (Chrome AEC3, mature 1:1 DSP). Publish every loss with side-by-side MP4s and `conversation.wav`, fix every real gap upstream (`moq`, `web-transport`, `kodecs`—Wasm AEC, `Client::rebind`, pure-Rust H.264), and make it one command for WebRTC, LiveKit, mediasoup, Pion, and `hls.js` maintainers to repro any cell and PR better tuning.

## Scale Compute, Prove Everything, Ship Fast

- **Fast, uncontended sweeps without amputating rigor.** Publish A/V Epoch 1 and Voice Epoch 4 cleanly on our dedicated benchmark host first; keep sweeps uncontended and fast—and decouple or shard suites across identical dedicated hardware if matrix growth outgrows one host—rather than cutting statistical power or dropping real failure modes.
- **Continuous upstream feedback, not a monthly museum.** Pair the immutable public scoreboard (`bench.moq.dev`, `summary.json`, `results.md`) with a fast inner loop (`just quick`) and automated per-PR/nightly upstream tracking and regression bisection for `moq`, `web-transport`, and `kodecs`.
- **Proof-carrying measurement & low-blast-radius publishing.** Back every integrity invariant with mechanical checks (property/metamorphic/ground-truth grader oracles, epoch SHA-256 locks, static adapter lints, one shared fail-closed verifier). Publish scheduled runs from a promoted release ref rather than raw `main` so immutable R2 is protected and agents can iterate boldly on `main` without compat shims.
- **Ruthless pruning & bold rewrites.** Ship measured runs fast instead of stacking pre-launch freezes or multi-epoch compat branches. Collapse duplicated A/V and Voice plumbing onto one shared runner, registry, and verifier; delete dead epochs, unused speculative scorers, compat branches, and bespoke adapter crates as soon as cleaner primitives land.

## Anti-Goals

- **No subjective verdicts.** Raw stats and paired frontiers only—no composite scores or winners without human studies.
- **No pre-launch perfectionism or held launches.** Ship measured runs promptly; never stall sweeps, weaken gates, or cherry-pick profiles to hide MoQ bugs or wait for speculative perfection.
- **No bespoke media engines.** Keep adapters paper-thin over shipped CLIs/SDKs; no DIY video/audio stacks, and retire `voice-moq-native` onto the stock `moq` CLI.
- **No unprincipled matrix bloat or flaky external dependencies.** Every scenario isolates one failure mode, and every run stays 100% deterministic and self-contained locally on controlled Linux netns/netem—no cloud inference APIs, Pipecat pipelines, SIP gateways, or physical radio labs.
