# [L] Voice AI anti-tamper orchestrator, impairment profiles, and Linux netem harness

## Goal

Extend `AGENTS.md` Anti-Tamper Rules 1, 2, 4, and 6 for Voice AI, define the
`profiles/voice-epoch-1/` impairment suite (including a bounded `max_latency`
Pareto grid), and extend `runner/` with the self-contained Voice AI adapter
contract (no Pipecat), Linux `netem`/netns packet-level anti-bypass harness +
unified `impairment.report.json`, Voice AI Clean baseline sanity gates, and
orchestrator-boundary socket/interface byte-counter snapshots for
post-interrupt wire-byte attribution.

## Plan

Decided 2026-12-18 (maintainer, `/quest-import` on
[moq-dev/bench#9](https://github.com/moq-dev/bench/issues/9)):

- ✅ Staged epic across `0.22.x` / `0.23` / `0.24` (rejected: monolithic wait
  on `0.24`; `0.22.x`-only with deferred follow-up; defer/close).
- ✅ Epoch phasing: publish `voice-epoch-1` on `0.22.x` axes first (uplink
  bursts/Pareto, downlink TTS bursts, IP-rebind, cold connect, baseline browser
  RIR-AEC), bump to `voice-epoch-2` for `0.23` barge-in, and `voice-epoch-3`
  for `0.24` Wasm Sonora AEC3 (rejected: hold launch until `0.23` barge-in).
- ✅ Post-interrupt wire-byte measurement: sample socket/interface byte
  counters at barge-in onset and speaker-silence in the orchestrator — works
  uniformly across `moq-shaper` and Linux `netem`/netns with zero new upstream
  `moq-dev/moq` blocker (rejected: upstream `moq-shaper` trace extension; drop
  wire bytes).
- ✅ Extend `AGENTS.md` Anti-Tamper Rules 1, 2, 4, and 6 inside this quest
  (audio-only Voice AI codecs Opus + `ws-pcm16`, Linux `netem`/netns
  anti-bypass proof via `unshare -Urn` veth + `tc -s qdisc` / `ip -s link`
  `>= 50%` byte floor, Voice AI Clean sanity gates, and unified
  `impairment.report.json`).

Implementation steps:

- **Update `AGENTS.md` Anti-Tamper Rules 1, 2, 4, and 6 (aligning Rule 3's
  codec check with Rule 1):**
  - Rule 1 (and Rule 3 codec check): allow audio-only Voice AI adapters
    transporting Opus, plus raw 24 kHz mono PCM16 solely for the explicit
    `ws-pcm16` OpenAI Realtime wire-format row, using each stack's built-in
    congestion control and adaptation (no bespoke rate controllers or custom
    frame droppers).
  - Rule 2: generalize impairment anti-bypass verification to cover both
    `moq-shaper --report` + `verify` (UDP transports) AND unprivileged Linux
    `unshare -Urn` veth + `tc netem` (`tc -s qdisc` / `ip -s link` verifying
    `>= 50%` of measured encoded media bytes traversed the impaired interface,
    plus netns IP rotation for TCP rebind), emitting a unified
    `impairment.report.json` alongside raw backend stats.
  - Rule 4: specify Voice AI Clean baseline sanity gates (48 kHz mono PCM16
    capture, `>= 98%` speech-frame coverage, ViSQOL v3, WER, and high-stakes
    entity accuracy floors) required before impaired Voice AI scenarios count.
  - Rule 6: cover `profiles/voice-epoch-*/` and `grader/voice/` under
    epoch-locking, paired coverage metrics, unified `impairment.report.json`,
    `adapter.json`, `voice-timeline.jsonl`, `transcript.json`, and playable
    `conversation.wav` / `comparison.mp4` evidence.
- **Impairment profiles (`profiles/voice-epoch-1/`):**
  - `clean` (`near-zero` baseline, sanity-gated).
  - Uplink cellular bufferbloat + **200 ms, 500 ms, and 1.5 s burst blackouts**
    placed *early*, *mid*, and *end* of utterance.
  - **Bounded `max_latency` Pareto grid** (keeping monthly `azure-x64` runtime
    practical): sweep `max_latency` budgets (e.g., `150 ms`, `350 ms`, `750 ms`,
    `1500 ms`, `3000 ms`) on representative mid-utterance **500 ms** and
    **1.5 s** blackouts, while running early/mid/end placements at default +
    one tuned budget across 3 fixed deterministic seeds.
  - Downlink **500 ms and 2 s blackouts** mid-TTS reply (at `t = 1.5 s` after
    TTFA on the faster-than-real-time TTS burst).
  - Mid-utterance **NAT / source-IP rebind** (`moq-shaper` `[[up.steps]]`
    `rebind = true` for UDP transports; netns veth IP rotation for TCP).
  - **Cold connect sweep** at `20 ms`, `80 ms`, and `200 ms` RTT.
  - **Baseline synthetic-RIR double-talk AEC** profile (clean network +
    deterministic RIR echo loop).
- **Self-contained Voice AI orchestrator (`runner/voice/`):**
  - Define the uniform audio-only Voice AI adapter CLI contract (caller↔agent
    endpoints, no Pipecat or external voice orchestration framework, explicit
    `--scenario`, `--max-latency-ms`, `--input-dir`, `--output-dir`,
    `--impairment-endpoint`, `--manifest-out`, `--events-out`).
  - Reuse `m0`'s exclusive host benchmark lock, CPU/RSS contention monitor,
    3-seed median + IQR aggregator, and all-or-nothing epoch packager
    (emitting `runs/voice-<epoch>/<run-id>/`, partitioned from `m0`).
  - Implement unprivileged Linux `unshare -Urn` veth + `tc netem` harness
    emitting unified `impairment.report.json` (`backend: "moq-shaper" |
    "linux-netem"`, impaired-direction bytes, `>= 50%` byte-floor verdict,
    rebind count).
  - Sample socket/interface byte counters (`moq-shaper` stats / `ip -s link`)
    at `barge_in_onset_ms` and `barge_in_stop_ms` in the orchestrator so
    post-interrupt wire-byte attribution works uniformly across UDP and TCP
    contenders when `voice-epoch-2` barge-in rows run.
  - Validate runtime-observed Voice AI `adapter.json` (transport, codec,
    bitrate/sample rate, pinned versions/SHAs, hop/veth binding, `max_latency`,
    negotiated WebRTC SDP features, AEC mode) and Voice AI Clean gates.
- **Unit & negative tests (`quest.toml` `pr` tier):**
  - Reject shaper/netem bypass (`< 50%` bytes), missing `rebind` transitions,
    codec mismatch (`ws-opus` vs `ws-pcm16`), Clean gate failure, host
    contention, and mixed-epoch or partial matrices.
  - Exercise `unshare -Urn` veth + `tc netem` byte-counter verification and
    orchestrator post-interrupt byte-counter snapshots on Linux.

## Hosts

- linux - packet-level TCP impairment (`unshare -Urn` veth + `tc netem`) and `tc`/`ip` byte-counter anti-bypass verification require Linux network namespaces

## Waiting

- moq-dev/moq: seeded UDP NAT/IP-rebind steps (`rebind = true` on `[[up.steps]]` and `rebinds` verification in `rs/moq-shaper`, planned in `quest/0.22.x/voice-ai-bench/shaper-rebind.md` via [moq-dev/moq#12529](https://github.com/moq-dev/moq/pull/12529)). Check: `moq-shaper` from the pinned `moq` flake input accepts `rebind = true` in a profile TOML and emits `rebinds >= 1` in `report.json`.

## Required

- [Dual 1:1 network impairment suite and anti-tamper orchestrator](/quest/m0/orchestrator.md) - shared runner lock, CPU/RSS contention monitor, `moq-shaper` harness, and all-or-nothing packager

## Related

- [moq-dev/bench#9](https://github.com/moq-dev/bench/issues/9) - parent Voice AI harness and contender matrix issue
- [Verify all Voice AI graders end-to-end against pinned corpus](/quest/m2/voice-grader/README.md) - `voice-epoch-1` audio grader invoked by `runner/voice/`
