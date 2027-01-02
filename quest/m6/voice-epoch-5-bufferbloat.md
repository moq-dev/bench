# [M] Stage Voice Epoch 5 competing-TCP bufferbloat scenarios

## Goal

Stage Voice Epoch 5 (`profiles/voice-epoch-5/policy.toml`, registered as
`staged = 5` in `profiles/voice/epochs.toml` while keeping active Voice Epoch 4
immutable), adding competing-TCP bufferbloat scenarios `caller-bloat` (uplink
1 Mbps / 1.5 s byte-bounded FIFO queue, swept across Voice's 100 ms / 1 s / 5 s
max-latency caps) and `tts-bloat` (downlink 1 Mbps / 1.5 s byte-bounded FIFO
queue pre-filled before the agent's 6× TTS burst), wired through `runner/voice/`,
`publish/voice.py`, and `site/` with zero adapter modifications.

## Plan

Decided 2026-12-29 (maintainer, `/quest-plan`):

- ✅ Preserve the staged Voice Epoch 4 cutover freeze and introduce Voice
  bufferbloat cleanly as Voice Epoch 5 (`quest/m6/`) after
  `/quest/m3/verify-voice-epoch-4.md` cuts over (rejected: fold Voice
  bufferbloat into Voice Epoch 4 before cutover; skip Voice bufferbloat).
- ✅ Add 2 competing-TCP Voice scenarios (`caller-bloat` + `tts-bloat`:
  1 Mbps / 1.5 s FIFO queue + competing TCP Cubic, matching `blackout-1500` /
  `tts-blackout-1500-mid` across Voice's 100 ms / 1 s / 5 s caps; 28 cells,
  ~25 min on 8 cores) using the shared `runner/cross_traffic.py` cross-traffic engine
  (rejected: add both 500 ms and 1.5 s queue depths for 56 cells; single-flow
  narrowband self-bloat).

Implementation steps:

- **Stage `profiles/voice-epoch-5/policy.toml` and `profiles/voice/epochs.toml`**
  (`AGENTS.md` Rule 6):
  - Copy `profiles/voice-epoch-4/policy.toml` to
    `profiles/voice-epoch-5/policy.toml`, bump `epoch = 5` and
    `schema_version`, and register `staged = 5` in `profiles/voice/epochs.toml`
    while keeping `active = 4` and `profiles/voice-epoch-{1..4}/` immutable.
  - **`[scenarios.caller-bloat]`** (`kind = "uplink-bloat"`, `direction = "up"`,
    `anchor = "utterance"`):
    - Link: `up = { delay = "30ms", rate = { bits_per_second = 1000000, burst = 1500, queue = "1.5s" } }`,
      `down = { delay = "30ms" }` using `netns.impair()`'s byte-bounded `tbf`
      queue (187.5 KB FIFO, matching `blackout-1500-*`'s 1.5 s duration and
      30 ms propagation delay).
    - Competing TCP Cubic upload (`10.231.0.1 -> 10.231.0.2:19231`) starts
      **during call setup (pre-filled before launching the caller)** using the
      deterministic pre-fill lead-in and `flows` count empirically calibrated
      on Linux Cubic + HyStart with the shared `runner/cross_traffic.py` cross-traffic
      helpers,
      holds the 1.5 s FIFO queue bloated through the utterance, and stops after
      `utterance + 5.5s` (plus Voice's deterministic per-seed offsets
      `[0, 150, 350]` ms) so queued speech drains cleanly within
      `recovery_timeout_ms`. Enforce `peak_backlog_bytes >= 0.8 * queue_bytes`
      and `start_backlog_bytes >= min_start_backlog_ratio * queue_bytes` at the
      `utterance` anchor (choosing `flows` or a calibrated
      `min_start_backlog_ratio` below the observed anchor backlog for every
      seed) in
      `impairment.report.json`
      so every published seed proves the ~1.5 s bloat was present across the
      utterance without voiding on a normal Cubic window reduction.
    - Automatically swept across Voice's 3 max-latency caps (`100 ms`, `1000 ms`,
      `5000 ms`) on MoQ rows (`18 cells`: `caller-bloat`,
      `caller-bloat-max-100`, `caller-bloat-max-5000`), placing 100 ms below
      the bloat, 1 s inside it, and 5 s above it.
  - **`[scenarios.tts-bloat]`** (`kind = "downlink-bloat"`, `direction = "down"`,
    `anchor = "utterance"`):
    - Link: `up = { delay = "20ms" }`,
      `down = { delay = "20ms", rate = { bits_per_second = 1000000, burst = 1500, queue = "1.5s" } }`
      using `netns.impair()`'s byte-bounded `tbf` queue (matching
      `tts-blackout-1500-mid`'s 1.5 s duration and 20 ms delay).
    - Competing TCP Cubic download (`10.231.0.2 -> 10.231.0.1:19231`) starts
      **well before the agent's reply** (at call setup or at `utterance` start
      with the empirically calibrated pre-fill lead-in and `flows` count from
      the shared `runner/cross_traffic.py` cross-traffic helpers,
      plus deterministic per-seed stop offsets `[-150, 0, 100]` ms after the
      reply window) and enforces `peak_backlog_bytes >= 0.8 * queue_bytes` plus
      `start_backlog_bytes >= min_start_backlog_ratio * queue_bytes` at
      `first-audio` (calibrated below the measured Cubic post-loss trough) in
      `impairment.report.json`, proving via live kernel counters that the 1.5 s
      downlink queue reached target bloat before the agent's 6× Opus TTS burst
      (~24 KB) crossed the wire.
    - Runs across all 10 Voice rows (`10 cells`; 28 Voice cells total for both
      scenarios).
- **Wire Voice runner and anti-bypass verification** (`AGENTS.md` Rules 2, 8):
  - Extend `runner/voice/{matrix,network,impairment,run}.py` so `uplink-bloat`
    and `downlink-bloat` scenarios install byte-bounded `tbf` queues via
    `netns.impair()` and schedule competing TCP Cubic cross-traffic via the
    shared `runner/cross_traffic.py` cross-traffic helpers,
    requiring zero adapter changes.
  - Compute Voice `>= 50%` directional byte floors strictly from media-only
    `clsact` port-filtered counters (excluding TCP port `19231`), and verify
    `cross_traffic.delivered_bytes > 0`,
    `start_backlog_bytes >= min_start_backlog_ratio * queue_bytes` (at
    `utterance` for `caller-bloat` and `first-audio` for `tts-bloat`,
    calibrated below the observed Cubic post-loss trough), and
    `peak_backlog_bytes >= 0.8 * queue_bytes`, recording all raw cross-traffic
    counters in `impairment.report.json`.
- **Publish & Voice site presentation** (`publish/`, `site/`):
  - Update `publish/voice.py`, `publish/synthetic_voice.py`,
    `site/src/lib/voice/run.ts`, `site/src/components/voice/Home.astro`
    (extending its hand-drawn `glyph()` helper for `uplink-bloat` /
    `downlink-bloat` cross-traffic groups), and `site/src/components/voice/Tradeoff.astro`
    (if retained after `m5/redesign-voice-pages-for-humans.md`) so
    `caller-bloat` (with its 100 ms / 1 s / 5 s budget lanes) and `tts-bloat`
    render cleanly beside `blackout-1500` and `tts-blackout-1500-mid` (neutral
    presentation, paired speech-coverage/WER/entity metrics, and playable
    `conversation.wav`, preserving retained Voice Epochs 1–4 rendering).
- **Tests & live validation**:
  - Add unit tests in `runner/test_voice.py`, `runner/test_voice_netem.py`,
    `publish/test_publish.py`, and `site/test/voice.test.ts` covering staged
    Voice Epoch 5 alongside Epochs 1–4 (including media-only byte-floor
    enforcement and pre-filled `tts-bloat` backlog checks).
  - Run live Linux `tc netem` captures (`--epoch 5`, seed 1) of `caller-bloat`
    (default, `-max-100`, `-max-5000`) and `tts-bloat` across `moq-js-direct`,
    `webrtc-chrome-tuned`, `ws-opus`, and `ws-pcm16`.
  - Run `just check` and `just ci`.

### Linux Cubic calibration

Measured with the shared cross-traffic harness: fourteen traced runs per queue,
ten on Linux 7.0.0 x86_64 and four on Linux 6.18.68 aarch64, both on shared
hosts. Each sampled `tbf` backlog and drops every ~50 ms with `ss -tinmo` and
`nstat` alongside. Times are from the flow's scheduled start.

| | 4 Mbit/s / 1 s (500,000 B) | 1 Mbit/s / 1.5 s (187,500 B) |
|---|---|---|
| 80% fill | 9.04-9.10 s | 6.63-6.73 s |
| First `tbf` drop | 9.85-9.89 s | 7.25-7.32 s |
| Startup recovery low | 395,154-399,696 B | 134,746-137,774 B in ten runs; 19,682-36,336 B in four |
| Second loss epoch starts | 14.18-14.23 s | 21.15-21.25 s, or 11.76-11.81 s after a deep startup drain |
| Lowest backlog after startup | 373,958-376,986 B | 136,260-145,344 B |

- Slow start's overshoot drops for about 1-1.5 s, so its burst always spans many
  samples, and its retransmissions can overflow the queue again. Drop bursts are
  about 1.0 queue delay apart within a recovery and at least 2.0 between loss
  epochs, so a trough must be read per epoch.
- The four deep 1 Mbit/s drains all fell in the startup recovery, bottoming
  about 11.7 s after the start. Each run, and no other, counted one
  `TCPLostRetransmit` and accrued 1.2-1.3 s of `rwnd_limited` time: the lost
  retransmission left a hole that filled the receive window and stalled the
  sender until it was repaired. At least 225,888 B stayed unsent and no RTO
  fired, so neither sender starvation nor a timeout caused them. No later epoch
  drained this way.
- An anchor before the startup recovery ends can therefore see about 10% of the
  1 Mbit/s queue. Place the `utterance` anchor after it, or before the first
  drop, when choosing `pre_fill` and `min_start_backlog_ratio`.
- `runner/test_cross_traffic.py` floors the post-startup low at 200,000 B and
  75,000 B, bounds the fill at 10 s, and excludes stop-edge samples.

## Required

- [Verify and cut over to Voice Epoch 4](/quest/m3/verify-voice-epoch-4.md) - keeps Voice Epoch 4 cutover undisturbed before staging Epoch 5
- [Fix cross-traffic accounting, sink lifecycle, and FlowObserver TCP scaling](/quest/m4/fix-cross-traffic-accounting-and-flow-observer.md) - fixes `CrossTraffic` sink lifecycle, EOF spin, and multi-flow HoL blocking before Voice Epoch 5 consumes it

## Hosts

- linux - live two-netns netem competing-TCP Voice captures run on Linux

## Related

- [Verify and cut over to Voice Epoch 5](/quest/m6/verify-voice-epoch-5.md) - full Epoch 5 rehearsal and cutover
