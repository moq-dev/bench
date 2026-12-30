# [M] Add shared runner-owned competing-TCP cross-traffic to runner/netns.py

## Goal

Build a single deterministic, runner-owned competing bulk TCP Cubic
cross-traffic generator inside `runner/netns.py` using a reserved non-ephemeral
TCP listener port (`CROSS_TRAFFIC_PORT = 19231`) on the existing veth addresses
(`10.231.0.1` ↔ `10.231.0.2`), byte-bounded `tbf` bottleneck queues for both
A/V and Voice bloat profiles, and kernel `clsact` port-filtered egress/ingress
counters that isolate media wire bytes from cross-traffic bytes so `>= 50%`
anti-bypass byte floors and media bitrate metrics stay airtight while both
flows share the exact same FIFO bottleneck queue without adding extra veth IP
addresses.

## Plan

Decided 2026-12-29 (maintainer, `/quest-plan`):

- ✅ Model new bufferbloat comparisons for both A/V and Voice with a single
  shared runner-owned competing bulk TCP cross-traffic generator in
  `runner/netns.py` saturating a real bottleneck FIFO queue alongside media,
  with strict media-only byte-floor accounting (rejected: single-flow `tbf`
  narrowband self-bloat only; adding AQM/`fq_codel` now).
- ✅ Preserve the A/V Epoch 1 pre-launch freeze by gating `runner/netns.py`
  cross-traffic changes behind `/quest/m4/runner-owned-netns-anti-bypass.md`
  (originally gated on the A/V Epoch 1 launch, now published).

Implementation steps:

- **Reserved-port cross-traffic isolation without extra veth IP addresses**
  (`AGENTS.md` Rule 2):
  - Add **no** extra IP addresses to the veth interfaces (adding secondary
    addresses breaks `rotate()` in `runner/voice/network.py` under
    `promote_secondaries=1`, causes `adapters/voice-webrtc-pion`
    `SetInterfaceFilter`/`ipv4Of()` to gather candidates on extra addresses,
    and violates Chromium WebRTC `pinCandidate()`'s single-candidate check).
  - Instead, define `CROSS_TRAFFIC_PORT = 19231` (strictly below Linux's
    default `net.ipv4.ip_local_port_range` `32768–60999`, verified outside the
    host's `ip_local_port_range` in `check_support()`) and bind the runner's
    TCP sink on `PEER_IP:19231` (uplink) or `IMPAIRED_IP:19231` (downlink)
    before launching adapters so no adapter can bind that port.
  - Integrate with the runner-owned veth flow observer from
    [Move L3/L4 socket anti-bypass into runner/netns.py](/quest/m4/runner-owned-netns-anti-bypass.md):
    account only the runner's own cross-traffic TCP 5-tuple(s) on port `19231`
    as cross-traffic, make the runner's TCP sink accept only connections from
    the runner's own sender socket(s), and fail closed if any adapter socket
    binds or transmits to/from TCP port `19231`.
- **Kernel `clsact` port-filtered media vs. cross-traffic counters**:
  - Replace/extend `Link.count_egress()` with `clsact` filters (`tc filter`
    `u32` or `flower`, verified in `check_support()`) installed on both veth
    ends (both **egress** pre-drop on the sending end and **ingress** post-drop
    delivered on the receiving end) when a profile configures `cross_traffic`:
    - `pref 10` / `pref 11`: match `protocol ip` TCP `dport == 19231` and TCP
      `sport == 19231` with a terminating `gact ok` action (`cross_traffic`
      counters, preventing fall-through).
    - `pref 20`: `matchall` with `action pass` (`media` counters covering 100%
      of non-cross-traffic UDP/TCP media packets, including across Voice
      `nat-rebind`).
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
- **Pure-Python deterministic bulk TCP Cubic generator & quantitative bloat
  verification**:
  - Implement a self-contained cross-traffic helper in `runner/netns.py` with
    zero new external dependencies (`iperf3` not required in `flake.nix`) and
    zero adapter changes:
    - Support `flows` (default `1`, configurable integer `>= 1`) and optional
      `pre_fill` (starting cross-traffic before launching the caller/anchor so
      Linux TCP Cubic's HyStart slow-start exit cannot prevent the bottleneck
      queue from reaching target bloat before measured media begins).
    - Start a lightweight TCP sink in the receiving namespace bound to
      `PEER_IP:19231` (uplink bloat) or `IMPAIRED_IP:19231` (downlink bloat),
      draining received bytes into a reusable buffer.
    - On the scheduled `start` edge (or during pre-fill before adapter launch),
      connect `flows` TCP sender socket(s) from the opposite veth IP to port
      `19231` with
      `setsockopt(socket.IPPROTO_TCP, socket.TCP_CONGESTION, b"cubic")`
      (failing loud if the kernel rejects `cubic`), pumping fixed 64 KB zero
      buffers until the scheduled `stop` edge, then closing cleanly. Both
      processes live inside the private PID namespace and are reaped on exit.
  - Record structured `cross_traffic` evidence for `impairment.report.json`:
    `direction`, `protocol: "tcp"`, `cc: "cubic"`, `port: 19231`, `flows`,
    `queue_bytes`, `scheduled_start_ms`, `actual_start_ms`,
    `scheduled_stop_ms`, `actual_stop_ms`, `offered_bytes`, `delivered_bytes`,
    `peak_backlog_bytes`, and `start_backlog_bytes` (when pre-filled before an
    anchor). Enforce on-schedule edges within `STEP_LATE_MS`,
    `delivered_bytes > 0`, and quantitative queue-fill floors
    (`peak_backlog_bytes >= min_peak_backlog_ratio * queue_bytes`, default
    `0.8`, plus `start_backlog_bytes >= min_start_backlog_ratio * queue_bytes`
    when a pre-filled anchor floor is configured — never merely `> 0`).
- **Unit and live Linux two-netns tests (including HyStart ramp calibration)**:
  - Add unit tests for profile schema validation, `clsact` port-filter counter
    parsing, cross-traffic schedule verification, and backlog floor rejection.
  - Add live unprivileged Linux two-netns tests (no media adapters required)
    proving:
    - Real Linux kernel TCP Cubic (with default HyStart enabled) saturates both
      a 4 Mbps / 1 s `tbf` queue and a 1 Mbps / 1.5 s `tbf` queue to `>= 80%`
      of `queue_bytes` with negligible CPU overhead, empirically measuring both
      the ramp time and steady-state post-loss Cubic trough so `(flows,
      pre_fill_s)` and `min_start_backlog_ratio` sit cleanly below the observed
      trough rather than flaking on a sawtooth dip.
    - Media-only `clsact` counters accurately isolate a concurrent UDP or TCP
      media flow on `10.231.0.1 <-> 10.231.0.2` (on non-`19231` ports) within
      one Ethernet frame, and fail the anti-bypass byte floor when media sends
      0 bytes even while megabytes of cross-traffic traverse port `19231`.
    - Existing non-cross-traffic A/V and Voice profiles (including Voice
      `nat-rebind`) keep identical addresses, behavior, and counter semantics.
  - Run `just check` and `just ci`.

## Required

- [Move L3/L4 socket anti-bypass into runner/netns.py](/quest/m4/runner-owned-netns-anti-bypass.md) - provides the runner-owned veth flow observer and preserves the A/V Epoch 1 freeze

## Hosts

- linux - two-netns veth, `tc clsact` port filters, `tbf` queues, and TCP Cubic socket tests run on Linux

## Related

- [Unify duplicated A/V and Voice netns supervision and evidence plumbing](/quest/m4/unify-av-voice-supervision.md) - parallel cleanup of shared counter and sampling helpers
- [Add A/V Epoch 2 competing-TCP bufferbloat scenario (tcp-bloat)](/quest/m4/av-epoch-2-tcp-bloat.md) - A/V Epoch 2 consumer
- [Stage Voice Epoch 5 competing-TCP bufferbloat scenarios](/quest/m5/voice-epoch-5-bufferbloat.md) - Voice Epoch 5 consumer
