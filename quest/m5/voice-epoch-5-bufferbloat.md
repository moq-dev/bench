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
  bufferbloat cleanly as Voice Epoch 5 (`quest/m5/`) after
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
    `site/src/lib/voice/run.ts`, `site/src/components/voice/Home.astro`, and
    `site/src/components/voice/Tradeoff.astro` so `caller-bloat` (with its
    100 ms / 1 s / 5 s budget lanes) and `tts-bloat` render cleanly beside
    `blackout-1500` and `tts-blackout-1500-mid` (neutral presentation, paired
    speech-coverage/WER/entity metrics, and playable `conversation.wav`,
    preserving retained Voice Epochs 1–4 rendering).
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

The shared cross-traffic harness was measured on Linux 7.0.0 with three
uncontended runs per queue. The 4 Mbit/s / 1 s queue (500,000 B) reached 80%
backlog at 9,047–9,087 ms, first recorded a `tbf` drop at 9,848–9,873 ms,
and measured first-cycle post-drop troughs of 380,014–383,042 B (median
381,528 B). The 1 Mbit/s / 1.5 s queue (187,500 B) reached 80% at
6,629–6,666 ms, first dropped at 7,256–7,301 ms, and measured first-cycle
post-drop troughs of 136,260–137,774 B (median 136,260 B).

The earlier 24,224 B reading came from the old fixed 5 s anchor, whose queue
backlog was only 90,840 B. `ss -ti` showed the initial Cubic loss recovery
with `cwnd` falling from about 183 to 127, `ssthresh=130`, and 58
retransmits. It was therefore the initial slow-start recovery drain, not a
steady-state trough. The live tests now anchor at the measured 80% fill point,
wait for that drop/fall/recovery event, and measure the following cycle. The
4 Mbit/s test uses a 20 s window and retains the 200,000 B occupancy floor.
The 1 Mbit/s test retains the 75,000 B trough and start-backlog floors. Both
tests retain the measured fill-time bound of less than 10 s and exclude
stop-edge samples. Two anchored runs with this complete-cycle tracker measured
136,260 B and 137,774 B. A ten-run shared-host stability sequence later
produced one 31,794 B trough on run 5 while the 75,000 B floor remained in
place. The host was concurrently loaded, and the sender's available process
telemetry did not establish whether that event was scheduler starvation or a
genuine Cubic cycle. The floor therefore remains unchanged and the PR is held
for that decision.

## Required

- [Verify and cut over to Voice Epoch 4](/quest/m3/verify-voice-epoch-4.md) - keeps Voice Epoch 4 cutover undisturbed before staging Epoch 5

## Hosts

- linux - live two-netns netem competing-TCP Voice captures run on Linux

## Related

- [Verify and cut over to Voice Epoch 5](/quest/m5/verify-voice-epoch-5.md) - full Epoch 5 rehearsal and cutover
