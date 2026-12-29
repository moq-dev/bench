# [M] Add shared runner-owned competing-TCP cross-traffic to runner/netns.py

## Goal

Build a single deterministic, runner-owned competing bulk TCP Cubic
cross-traffic generator inside `runner/netns.py` using dedicated veth addresses
(`10.231.0.4` ↔ `10.231.0.5`) on the existing `10.231.0.0/29` link, byte-bounded
`tbf` bottleneck queues for both A/V and Voice bloat profiles, and kernel
`clsact` IP-filtered egress/ingress counters that isolate media wire bytes from
cross-traffic bytes so `>= 50%` anti-bypass byte floors and media bitrate metrics
stay airtight while both flows share the exact same FIFO bottleneck queue.

## Plan

Decided 2026-12-29 (maintainer, `/quest-plan`):

- ✅ Model new bufferbloat comparisons for both A/V and Voice with a single
  shared runner-owned competing bulk TCP cross-traffic generator in
  `runner/netns.py` saturating a real bottleneck FIFO queue alongside media,
  with strict media-only byte-floor accounting (rejected: single-flow `tbf`
  narrowband self-bloat only; adding AQM/`fq_codel` now).
- ✅ Preserve the A/V Epoch 1 pre-launch freeze by gating `runner/netns.py`
  cross-traffic changes behind `/quest/m4/runner-owned-netns-anti-bypass.md`
  (transitively gated on `/quest/m1/site-and-schedule.md`).

Implementation steps:

- **Dedicated cross-traffic veth addresses and anti-bypass isolation**
  (`AGENTS.md` Rule 2):
  - Add `CROSS_IMPAIRED_IP = "10.231.0.4"` and `CROSS_PEER_IP = "10.231.0.5"`
    in `runner/netns.py` (using unused host addresses inside the existing
    `10.231.0.0/29` veth subnet). Configure both addresses in `setup()` along
    with permanent ARP neighbor entries on both namespaces so ARP never injects
    packets into the seeded impairment stream.
  - Integrate with the runner-owned veth flow observer from
    [Move L3/L4 socket anti-bypass into runner/netns.py and unify A/V and Voice supervision](/quest/m4/runner-owned-netns-anti-bypass.md):
    account `10.231.0.4 <-> 10.231.0.5` TCP flows strictly as runner-owned
    cross-traffic and keep adapter media flow verification strictly restricted
    to `{10.231.0.1, 10.231.0.3} <-> 10.231.0.2` (failing closed if any adapter
    process binds or transmits on `.4`/`.5`).
- **Kernel `clsact` IP-filtered media vs. cross-traffic counters**:
  - Replace/extend `Link.count_egress()` with IP-matched `clsact` filters
    (`tc filter` `u32` or `flower`, verified in `check_support()`) installed on
    both veth ends:
    - **Egress (pre-drop)** on the sending end: separate byte/packet counters
      for media IPs (`{10.231.0.1, 10.231.0.3} <-> 10.231.0.2`) vs.
      cross-traffic IPs (`10.231.0.4 <-> 10.231.0.5`).
    - **Ingress (post-drop delivered across the bottleneck qdisc)** on the
      receiving end: separate byte/packet counters for media IPs vs.
      cross-traffic IPs.
  - Keep both flows sharing the exact same root `tbf` split → `netem`
    delay/jitter/loss → `tbf` byte-bounded FIFO bottleneck queue so competing
    TCP Cubic genuinely bloats the queue experienced by media (`qdisc` `backlog`
    and `drops` measure combined FIFO occupancy).
  - Support `netns.impair()`'s byte-bounded `tbf` bottleneck stage for Voice
    cross-traffic profiles too (instead of packet-limited `netem limit`),
    because mixing 1500 B TCP segments with ~80 B Opus packets in a
    packet-limited `netem` queue distorts FIFO time depth by >10×.
  - Expose clean `netns` helpers for reading media-only offered/delivered bytes
    and cross-traffic offered/delivered bytes so both A/V (`runner/transport.py`)
    and Voice (`runner/voice/{network,impairment}.py`) enforce `>= 50%`
    anti-bypass byte floors and media wire-rate metrics strictly from
    media-only counters, never letting megabytes of background TCP mask a
    bypassed or silent adapter.
- **Pure-Python deterministic bulk TCP Cubic generator**:
  - Implement a self-contained cross-traffic helper in `runner/netns.py` with
    zero new external dependencies (`iperf3` not required in `flake.nix`) and
    zero adapter changes:
    - Start a lightweight TCP sink in the receiving namespace bound to
      `CROSS_PEER_IP` (uplink bloat) or `CROSS_IMPAIRED_IP` (downlink bloat),
      draining received bytes into a reusable buffer.
    - On the scheduled `start` edge in `PhaseSupervisor`, connect a TCP sender
      bound to the opposite `CROSS_*` IP with
      `setsockopt(socket.IPPROTO_TCP, socket.TCP_CONGESTION, b"cubic")`
      (failing loud if the kernel rejects `cubic`), pumping fixed 64 KB zero
      buffers until the scheduled `stop` edge, then closing cleanly. Both
      processes live inside the private PID namespace and are reaped on exit.
  - Record structured `cross_traffic` evidence for `impairment.report.json`:
    `direction`, `protocol: "tcp"`, `cc: "cubic"`, `scheduled_start_ms`,
    `actual_start_ms`, `scheduled_stop_ms`, `actual_stop_ms`, `offered_bytes`,
    `delivered_bytes`, `peak_backlog_bytes`, and `start_backlog_bytes` (when
    pre-filled before a downstream anchor). Verify on-schedule edges within
    `STEP_LATE_MS`, `delivered_bytes > 0`, and `peak_backlog_bytes > 0`.
- **Unit and live Linux two-netns tests**:
  - Add unit tests for profile schema validation, `clsact` counter parsing, and
    cross-traffic schedule verification.
  - Add live unprivileged Linux two-netns tests (no media adapters required)
    proving:
    - Bulk TCP Cubic saturates both a 4 Mbps / 1 s `tbf` queue and a 1 Mbps /
      1.5 s `tbf` queue to >50% of queue capacity with negligible CPU overhead.
    - Media-only `clsact` counters accurately isolate a concurrent UDP flow on
      `10.231.0.1 <-> 10.231.0.2` within one Ethernet frame, and fail the
      anti-bypass byte floor when media sends 0 bytes even while megabytes of
      cross-traffic traverse the veth.
    - Existing non-cross-traffic A/V and Voice profiles keep identical behavior
      and counter semantics.
  - Run `just check` and `just ci`.

## Required

- [Move L3/L4 socket anti-bypass into runner/netns.py and unify A/V and Voice supervision](/quest/m4/runner-owned-netns-anti-bypass.md) - provides the runner-owned veth flow observer and unified supervision layer (and preserves the A/V Epoch 1 freeze)

## Hosts

- linux - two-netns veth, `tc clsact` IP filters, `tbf` queues, and TCP Cubic socket tests run on Linux

## Related

- [Add A/V Epoch 2 competing-TCP bufferbloat scenario (tcp-bloat)](/quest/m4/av-epoch-2-tcp-bloat.md) - A/V Epoch 2 consumer
- [Stage Voice Epoch 5 competing-TCP bufferbloat scenarios](/quest/m5/voice-epoch-5-bufferbloat.md) - Voice Epoch 5 consumer
