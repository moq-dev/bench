# [S] Split runner/netns.py monolith into focused netns, flows, cross-traffic, and wire modules

## Goal

Decompose the 1,410-line `runner/netns.py` monolith into four focused,
cohesive modules (`runner/netns.py`, `runner/flows.py`,
`runner/cross_traffic.py`, and `runner/wire.py`) with direct caller imports and
zero compatibility re-export shims, reducing merge-conflict churn and
tightening `quest.toml` cache boundaries before `m5` adds Voice competing-TCP
bufferbloat.

## Plan

Decided 2026-12-30 (maintainer, `/quest-plan` from 2026-12-31 24h PR audit):

- ✅ Split `runner/netns.py` cleanly into focused modules with direct imports
  (no re-export shim layer) after PRs `#320`, `#317`, `#330`, and `#336` grew
  it to 1,410 LOC across 6 PRs in 24 hours (rejected: leave as one monolith
  heading into `m5`; add compatibility re-exports inside `runner/netns.py`).

Implementation steps:

- **Split `runner/netns.py` along its four natural subsystem boundaries**:
  - `runner/netns.py`: Linux netns/veth setup (`Link`, `setup`, `check_support`,
    `ROLE`), `tc` qdisc/filter projection (`impair`, `step`, `bottleneck`,
    `packet_queue`, `netem_qdisc`, `qdisc_counters`, `filter_counters`,
    `media_counter`, `cross_traffic_counter`, `netem_seed`, `verify_backend`,
    `duration`, `delay`, `backlog`, `split`, `impair_packets`), and shared
    network constants (`IMPAIRED_IP`, `PEER_IP`, `REBOUND_IP`,
    `CROSS_TRAFFIC_PORT`, etc.).
  - `runner/flows.py`: kernel L3/L4 socket/packet anti-bypass (`protocol`,
    `established`, `packet_flow`, `exclude_page_socket`, `FlowObserver`,
    `media_flows`, `primary_flow`, `flow_pair`, `check_pair`).
  - `runner/cross_traffic.py`: runner-owned TCP Cubic bulk cross-traffic
    (`cross_traffic_spec`, `bottleneck_qdisc`, `cross_traffic_counters`,
    `cross_traffic_queue_bytes`, `cross_traffic_schedule`,
    `verify_cross_traffic_evidence`, `reject_cross_traffic_port`,
    `_CROSS_TRAFFIC_SENDER`, `_CROSS_TRAFFIC_SINK`, `CrossTraffic`).
  - `runner/wire.py`: process/clock/wire-series supervision (`now`, `on_clock`,
    `read_origin`, `read_event_anchor`, `read_ready`, `qdisc_sample`,
    `verify_wire_series`, `verify_phase_schedule`, `interface_wire`,
    `WireSeries`, `check_schedule`, `mismatch`, `checked`, `verify_pids`,
    `verify_server`, `process`, `check_exit`, `watch`, `PhaseSupervisor`).
- **Update callers directly (no re-export shims)**:
  - Migrate all imports across `runner/`, `runner/voice/`, `adapters/`, and
    tests directly to the owning module (avoid re-exporting moved symbols from
    `runner/netns.py` so `test_cache.py` and readers see real module
    boundaries).
  - Update `quest.toml` `paths` entries so `netem-oracle`, `cross-traffic`,
    and suite tests reference only the submodules they actually import,
    verified by `python3 -m unittest -v test_cache`.
- **Keep behavior 100% invariant**:
  - Make this a pure structural refactor — zero behavioral, schema, or netem
    changes.
  - Run `just check` and `just ci`.

## Hosts

- linux - `netem-oracle`, `cross-traffic`, and two-netns live suites run on Linux

## Related

- [Stage Voice Epoch 5 competing-TCP bufferbloat scenarios](/quest/m5/voice-epoch-5-bufferbloat.md) - consumes `runner/cross_traffic.py` cleanly without conflicting on `FlowObserver` or `PhaseSupervisor`
