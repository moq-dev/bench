# [S] Split runner/netns.py monolith into acyclic netns, flows, cross-traffic, and wire modules

## Goal

Decompose the 1,410-line `runner/netns.py` monolith into four acyclic, focused
modules (`runner/netns.py`, `runner/flows.py`, `runner/cross_traffic.py`, and
`runner/wire.py`) with direct caller imports and zero compatibility re-export
shims, reducing merge-conflict churn and tightening `quest.toml` cache
boundaries for `netem-oracle` and `cross-traffic` before `m5` adds Voice
competing-TCP bufferbloat.

## Plan

Decided 2026-12-31 (maintainer, `/quest-plan` from 2026-12-31 UTC 24h PR audit):

- ✅ Split `runner/netns.py` cleanly into an acyclic four-module DAG with
  direct imports (no re-export shim layer) after PRs `#320`, `#317`, `#330`,
  and `#336` grew it to 1,410 LOC across 6 PRs in 24 hours (rejected: leave as
  one monolith heading into `m5`; add compatibility re-exports inside
  `runner/netns.py`).

Implementation steps:

- **Split `runner/netns.py` into a strict acyclic DAG** (bottom-up dependency
  order, zero cycles):
  1. **Leaf layer — `runner/netns.py`** (imports **none** of `flows`,
     `cross_traffic`, or `wire`): shared network/port/timing constants
     (`IMPAIRED_IP`, `PEER_IP`, `REBOUND_IP`, `ETHERNET`, `FRAME`,
     `STEP_LATE_MS`, `CROSS_TRAFFIC_PORT`, `CROSS_TRAFFIC_SOURCE_PORT`,
     `MAX_CROSS_TRAFFIC_FLOWS`, `ROLE`), shared leaf helpers (`mismatch`,
     `now`, `check_schedule`, `duration`, `delay`, `backlog`,
     `cross_traffic_spec`, `reject_cross_traffic_port`), Linux netns/veth
     setup (`Link`, `setup`, `check_support`), and `tc` qdisc/filter shaping
     (`impair`, `step`, `bottleneck`, `packet_queue`, `netem_qdisc`,
     `qdisc_counters`, `filter_counters`, `media_counter`,
     `cross_traffic_counter`, `netem_seed`, `verify_backend`, `split`,
     `impair_packets`).
  2. **Mid layer — `runner/flows.py`** (imports only from `runner/netns.py`):
     kernel L3/L4 socket/packet anti-bypass (`protocol`, `established`,
     `packet_flow`, `exclude_page_socket`, `FlowObserver`, `media_flows`,
     `primary_flow`, `flow_pair`, `check_pair`).
  3. **Mid layer — `runner/cross_traffic.py`** (imports only from
     `runner/netns.py`): runner-owned TCP Cubic bulk cross-traffic
     (`bottleneck_qdisc`, `cross_traffic_counters`,
     `cross_traffic_queue_bytes`, `cross_traffic_schedule`,
     `verify_cross_traffic_evidence`, `_CROSS_TRAFFIC_SENDER`,
     `_CROSS_TRAFFIC_SINK`, `CrossTraffic`).
  4. **Top layer — `runner/wire.py`** (imports from `runner/netns.py`,
     `runner/flows.py`, and `runner/cross_traffic.py`): process/clock/wire-
     series supervision (`on_clock`, `read_origin`, `read_event_anchor`,
     `read_ready`, `qdisc_sample`, `verify_wire_series`,
     `verify_phase_schedule`, `interface_wire`, `WireSeries`, `checked`,
     `verify_pids`, `verify_server`, `process`, `check_exit`, `watch`,
     `PhaseSupervisor`).
- **Update all callers and quest references directly (no re-export shims)**:
  - Migrate all imports across `runner/`, `runner/voice/`, `publish/`
    (including `publish/synthetic.py` and `publish/synthetic_voice.py`),
    `adapters/`, and tests directly to the owning module (avoid re-exporting
    moved symbols from `runner/netns.py`).
  - Update `quest.toml` `paths` entries so `netem-oracle` tracks only
    `runner/netns.py` (not `flows.py`, `cross_traffic.py`, or `wire.py`),
    `cross-traffic` tracks only `runner/netns.py` and `runner/cross_traffic.py`
    (not `flows.py` or `wire.py`), and all other suites match their real
    imports, verified by `python3 -m unittest -v test_cache`.
  - Retarget open quest docs that point to `runner/netns.py` for moved
    subsystems in the same PR (`quest/m5/voice-epoch-5-bufferbloat.md`,
    `quest/m5/README.md`, `quest/m4/retire-voice-moq-native-crate.md`, and
    `quest/m4/retire-moq-rust-log-scraping.md`).
- **Keep behavior 100% invariant**:
  - Make this a pure structural refactor — zero behavioral, schema, or netem
    changes.
  - Run `just check` and `just ci`.

## Hosts

- linux - `netem-oracle`, `cross-traffic`, and two-netns live suites run on Linux

## Related

- [Stage Voice Epoch 5 competing-TCP bufferbloat scenarios](/quest/m5/voice-epoch-5-bufferbloat.md) - consumes `runner/cross_traffic.py` cleanly without conflicting on `FlowObserver` or `PhaseSupervisor`
