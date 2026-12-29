# [M] Move L3/L4 socket anti-bypass into runner/netns.py

## Goal

Enforce L3/L4 flow, interface, and `nat-rebind` anti-bypass verification inside
the runner's `netns` supervisor (covering connected TCP sockets and unconnected
UDP/QUIC flows) rather than inside untrusted adapters, and delete adapter-side
raw packet sniffing (`AF_PACKET`) and `/proc/net/udp` / `ss` scrapers.

## Plan

Decided 2026-12-28 (maintainer, `/quest-plan` in PR `#258`; narrowed during
`/quest-plan` parallel-unblocking audit):

- ✅ Move network-layer anti-bypass observation into `runner/netns.py` (gated
  on `/quest/m1/site-and-schedule.md` to preserve the A/V Epoch 1 freeze) and
  update `/quest/m4/epoch-2-tcp-playback-plumbing.md` to reuse it for TCP
  instead of adding `/proc/net/tcp` parsing to `adapters/chromium/driver.mjs`
  (rejected: keep adapter-side `/proc/net/{udp,tcp}` and `AF_PACKET` sniffers).
- ✅ Split A/V + Voice supervision deduplication into parallel
  [Unify duplicated A/V and Voice netns supervision and evidence plumbing](/quest/m4/unify-av-voice-supervision.md)
  so `/quest/m4/epoch-2-tcp-playback-plumbing.md` waits only on the narrow
  runner-owned TCP/UDP socket anti-bypass contract (rejected: keep unrelated
  supervision refactoring on the Epoch 2 critical path).

Implementation steps:

- **Add runner-owned namespace flow & socket observers in `runner/netns.py`**:
  - **Unconnected UDP / QUIC flows** (`moq-native-*`, QUIC relays, WebRTC UDP,
    `nat-rebind`): `SOCK_DIAG` cannot see remote peers on unconnected UDP
    sockets, so run a **runner-owned veth flow observer** inside the
    namespaces `PhaseSupervisor` already owns (e.g., a runner-owned `AF_PACKET`
    header tap on `veth-a`/`veth-c` or `tc`/eBPF flow counters) that records
    observed IPv4 `(src_ip:port, dst_ip:port, proto, interface)` media flows
    and live `10.231.0.1 -> 10.231.0.3` source-IP transitions independently of
    adapter code (`AGENTS.md` Rules 2, 8).
  - **Connected sockets & TCP** (`websocket-tcp`, `hls-tcp`, `ll-hls-tcp`,
    WebSocket Voice): pair `SOCK_DIAG` / `ss` in the impaired and peer
    namespaces with the veth flow observer to verify exact established TCP
    tuples (`10.231.0.1:<port> -> 10.231.0.2:<port>`).
  - **Scope no-loopback enforcement strictly to the impaired namespace**:
    verify that the impaired client's media flows cross `veth-*` to
    `10.231.0.2:<port>` with zero off-veth or loopback bypass in the impaired
    namespace, while explicitly allowing peer-namespace loopback legs
    (`127.0.0.1`) used by relay and SFU topologies (`moq-native-relay`,
    `moq-js-relay`, `webrtc-livekit-sfu`, `webrtc-mediasoup-sfu`) where the
    unimpaired peer shares a namespace with its server by design.
  - Cross-check runner-observed flows against any stack-native pair the adapter
    reports (such as WebRTC `ice_pair`), never trusting the adapter alone for
    kernel socket truth.
- **Delete adapter-side sniffers and socket scrapers (`AGENTS.md` Rule 8)**:
  - Delete `Peers` (`AF_PACKET` raw socket sniffer) and `Hops` (`/proc/net/udp`
    poller) from `adapters/voice-moq-js/evidence.py`.
  - Delete `ss -Huan` socket scraping (`hop()`) and adapter-reported
    `accepted.json` IP-pair reliance from `adapters/moq-native/adapter.py` and
    `adapters/moq-js-direct/run`. Have the `runner/netns.py` veth flow observer
    supply the manifest `hop` that `runner/transport.py` validates and
    `publish/run.py` publishes.
  - Supply runner-observed `peer_history` for both `moq-js-direct` and
    `moq-js-relay` when removing `Peers`. Preserve initial caller and port
    checks in `runner/voice/contract.py` even on Clean. Verify migration in
    `runner/voice/network.py` from the same impaired-leg flow history.
  - Verify the kernel address rotation separately from live flow migration.
    Epoch 3 requires a positive transition count. For Epoch 4, test a shipped
    stack that stays on the old address as well as one that migrates. Record
    `rebinds = 0` and preserve any genuinely observed `rebind_detected_ms` (or
    `null` when undetected) for non-recovery, and grade the outage under the
    existing Voice contract.
  - Delete `localHop()` (`/proc/net/udp` parsing) from
    `adapters/chromium/driver.mjs`, and remove the retired `rule8-socket-scraper`
    entries from `adapters/integrity_allowlist.json` once
    [Add PR-tier static linter for AGENTS.md Rules 3 and 8](/quest/m3/static-adapter-integrity-lint.md)
    is in place.
- **Validation**:
  - Add unit and live Linux two-netns tests proving the runner-owned observers
    detect unconnected UDP/QUIC peer tuples, connected TCP tuples, `nat-rebind`
    source-IP transitions, allow peer-namespace loopback on relay/SFU cells,
    and reject impaired-namespace loopback/off-veth or wrong-protocol bypasses
    with zero adapter sniffer code.
  - Run `just check` and `just ci`.

## Required

- [Publish the first A/V run and launch bench.moq.dev](/quest/m1/site-and-schedule.md) - respects the A/V Epoch 1 pre-launch freeze

## Hosts

- linux - two-netns netem supervision, veth flow / `SOCK_DIAG` observation, and TCP/UDP anti-bypass tests run on Linux

## Related

- [Epoch 2 TCP playback and anti-bypass plumbing](/quest/m4/epoch-2-tcp-playback-plumbing.md) - downstream consumer of runner-owned TCP hop anti-bypass
- [Unify duplicated A/V and Voice netns supervision and evidence plumbing](/quest/m4/unify-av-voice-supervision.md) - parallel `runner/netns.py` supervision deduplication split off the Epoch 2 critical path
- [Extend the declarative metric and epoch registry to A/V](/quest/m4/av-metric-registry.md) - sibling Epoch 2 A/V foundation
- [Retire MoQ RUST_LOG regex scrapers onto structured CLI and relay telemetry](/quest/m4/retire-moq-rust-log-scraping.md) - downstream consumer of runner-owned direct-row hop verification
- [Retire adapters/voice-moq-native into stock moq CLI and drop Cargo from flake.nix](/quest/m4/retire-voice-moq-native-crate.md) - downstream consumer of runner-owned direct-row `nat-rebind` source-IP transition tracking
