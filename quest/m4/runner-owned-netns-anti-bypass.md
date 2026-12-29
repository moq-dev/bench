# [M] Move L3/L4 socket anti-bypass into runner/netns.py and unify A/V and Voice supervision

## Goal

Enforce L3/L4 socket, interface, and `nat-rebind` anti-bypass verification
inside the runner's `netns` supervisor (covering UDP, QUIC, and TCP) rather
than inside untrusted adapters, delete adapter-side raw packet sniffing
(`AF_PACKET`) and `/proc/net/udp` / `ss` scrapers, and unify the duplicated
A/V and Voice wire-series, `impairment.report.json`, and lifecycle supervision
plumbing in `runner/`.

## Plan

Decided 2026-12-28 (maintainer, `/quest-plan`):

- ✅ Move network-layer anti-bypass observation into `runner/netns.py` (gated
  on `/quest/m1/site-and-schedule.md` to preserve the A/V Epoch 1 freeze) and
  update `/quest/m4/epoch-2-tcp-playback-plumbing.md` to reuse it for TCP
  instead of adding `/proc/net/tcp` parsing to `adapters/chromium/driver.mjs`
  (rejected: keep adapter-side `/proc/net/{udp,tcp}` and `AF_PACKET` sniffers).

Implementation steps:

- **Add a runner-owned namespace socket/flow observer in `runner/netns.py`**:
  - Inside the impaired and peer network namespaces already owned by
    `PhaseSupervisor`, sample active UDP and TCP sockets (via netlink
    `SOCK_DIAG` / `ss` inside the namespaces) to record every observed
    `(local, remote, protocol, interface)` tuple and live source-IP migration
    (`10.231.0.1` → `10.231.0.3` on `nat-rebind`) independently of adapter
    code (`AGENTS.md` Rule 2).
  - Verify from the supervisor side that media traffic crossed `veth-*` to
    `10.231.0.2:<port>` on the expected protocol (UDP vs. TCP) and that no
    off-veth or loopback bypass occurred; cross-check against any stack-native
    pair the adapter reports (such as WebRTC `ice_pair`), while never trusting
    the adapter alone for kernel socket truth.
- **Delete adapter-side sniffers and socket scrapers (`AGENTS.md` Rule 8)**:
  - Delete `Peers` (`AF_PACKET` raw socket sniffer) and `Hops` (`/proc/net/udp`
    poller) from `adapters/voice-moq-js/evidence.py`.
  - Delete `ss -Huan` socket scraping from `adapters/moq-native/adapter.py`.
  - Delete `localHop()` (`/proc/net/udp` parsing) from
    `adapters/chromium/driver.mjs`.
- **Unify duplicated A/V and Voice supervision and evidence plumbing**:
  - Collapse overlapping qdisc counter, wire-series sampling, and phase-step
    verification shared between `runner/transport.py` and
    `runner/voice/{network,impairment,contract}.py` behind shared `netns`
    helpers while preserving read compatibility with retained A/V Epoch 1 and
    Voice Epoch 1–3 evidence bundles (`AGENTS.md` Rule 6).
  - Standardize the adapter ready/origin/event announcement path for Epoch 2+
    so new adapters (`m4` HLS, LL-HLS, QMux WebSocket) do not invent another
    ad-hoc control-dir polling or Unix-socket HTTP protocol.
- **Validation**:
  - Add unit and live Linux two-netns tests proving the runner-owned observer
    detects UDP/QUIC hops, TCP hops, `nat-rebind` source-IP transitions, and
    rejects loopback/off-veth or wrong-protocol bypasses without any adapter
    sniffer code.
  - Run `just check` and `just ci`.

## Required

- [Publish the first A/V run and launch bench.moq.dev](/quest/m1/site-and-schedule.md) - respects the A/V Epoch 1 pre-launch freeze

## Hosts

- linux - two-netns netem supervision, `SOCK_DIAG` / `ss` observation, and TCP/UDP anti-bypass tests run on Linux

## Related

- [Epoch 2 TCP playback and anti-bypass plumbing](/quest/m4/epoch-2-tcp-playback-plumbing.md) - downstream consumer of runner-owned TCP hop anti-bypass
- [Extend the declarative metric and epoch registry to A/V](/quest/m4/av-metric-registry.md) - sibling Epoch 2 A/V foundation
