# [M] Spike deterministic 1-to-many relay fan-out and scaling harness

## Goal

Design and prove a deterministic Linux netns 1-to-many fan-out benchmark
harness on our dedicated Linux hardware (`VISION.md` North-Star Bet #3:
*"1-to-many relay fan-out and CPU/RAM/tail-latency scaling (10 → 1,000
heterogeneous viewers) vs. SFUs, WHEP, LL-HLS, and HLS"*), settling the exact
viewer-simulation architecture, multi-class `tc netem` impairment isolation,
anti-bypass verification, and server resource budgets before opening full
contender implementation quests.

## Plan

Decided 2027-01-01 (maintainer, `/quest-plan` vision backlog audit):

- ✅ Start `m9` with a focused `[M]` harness spike rather than speculatively
  writing contender quests before proving how `10 → 100 → 1,000` heterogeneous
  viewers fit inside one dedicated Linux benchmark host without triggering
  `host.py` CPU contention or distorting server measurements (`AGENTS.md` Rules
  2 & 5).

Implementation steps:

- **Prototype and measure heterogeneous fan-out topology in Linux netns**:
  - Design a 3-namespace (or multi-class `htb`/`netem`) topology:
    1. `publisher` netns (1 sender publishing the 3-rung H.264 + Opus ladder),
    2. `server` netns (`moq-relay`, LiveKit SFU, mediasoup SFU, or `moq export
       hls` pinned to a dedicated server core set via `taskset`/cgroup so
       subscriber CPU cannot skew server `cpu_per_s` / `peak_rss_mb`), and
    3. `viewers` netns with grouped heterogeneous impairment classes (e.g., 70%
       clean broadband, 20% `cellular-step`, 10% `low-bw` / `lossy-wifi`)
       enforced in kernel via `tc` classful queuing (`htb` + child `netem` /
       `tbf` per viewer class) so impaired viewers cannot starve clean viewers
       and kernel counters verify per-class egress bytes (`AGENTS.md` Rule 2).
- **Settle the hybrid graded + lightweight headless subscriber model**:
  - Full H.264 decoding + Chromium for 1,000 viewers is impossible on one host.
    Prototype and measure two clean subscriber tiers running simultaneously
    against the real server:
    - **Graded probe viewers** (e.g. 1 clean + 1 impaired full-decode viewer
      per class) feeding the existing black-box A/V grader for VMAF, freezes,
      and latency under load;
    - **Load viewers** (`N - K` real protocol subscribers over real QUIC /
      WebRTC / HTTP connections pulling actual media bytes without video
      decode, reporting join latency, received bytes, and stall/drop counts
      from stock CLI/SDK stats).
  - Measure host CPU headroom, RAM footprint, socket/fd limits, and `host.py`
    run-queue wait (`<= 20 ms`) at `N = 10`, `N = 100`, and `N = 1,000` on
    `moq-relay` and at least one SFU (`LiveKit` or `mediasoup`) to determine
    exact feasible fan-out steps and core-pinning isolation rules.
- **Deliver the settled design spec & follow-up quests**:
  - Write a concise design doc (`runner/fanout/README.md` or spike report)
    documenting measured resource ceilings, server CPU/RAM/tail-latency/join
    metric definitions, kernel anti-bypass proofs for multi-class fan-out, and
    whether `1,000` viewers requires a dedicated second host or fits via
    core-partitioned single-host measurement.
  - Keep any prototype code behind tests (or delete throwaway spike scripts
    once the spec is recorded) and plan the concrete `m9` implementation quests
    (harness core, `moq-relay` / SFU / HLS / WHEP fan-out adapters, site
    scaling curves) via `/quest-plan`.
- Run `just check`.

## Hosts

- linux - multi-netns `tc` classful impairment and 10–1,000 viewer scaling measurements run on Linux

## Related

- [Verify Epoch 2 HLS, QMux WebSocket, latency budgets, and TCP bufferbloat](/quest/m4/verify-epoch-2-hls-ws-and-bundle.md) - establishes the Epoch 2 playback arms (`moq-js-ws`, `hls-ll`, `hls-classic`) reused as fan-out contenders
- [Add WHEP playback arm in staged A/V Epoch 3](/quest/m10/whep-playback-arm.md) - adds WHEP as an additional fan-out contender
