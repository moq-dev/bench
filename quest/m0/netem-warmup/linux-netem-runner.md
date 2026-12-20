# [L] Linux two-netns veth + tc netem harness for m0 A/V runner

## Goal

Replace loopback `moq-shaper` proxying in the `m0` A/V benchmark runner with an
unprivileged Linux two-netns `veth` + `tc netem` harness (aligned with Voice
AI's all-`tc netem` architecture) so every WebRTC and MoQ transport shares
neutral kernel-level L3 impairment, byte accounting, and structural anti-bypass,
with profile `[[steps]]` anchored to steady-state start (`origin_ms + warmup_s`),
and migrate the already-landed `m0` adapters (`webrtc-pion-p2p` and
`webrtc-str0m-p2p`) to the new two-role netns contract.

## Plan

Routing `m0` through loopback `moq-shaper` (`127.0.0.1` -> `127.0.0.2`) forced
every WebRTC adapter to implement fragile SDP host-candidate rewriting, trickle
suppression, and peer-reflexive ICE tricks (e.g.
[moq-dev/bench#20](https://github.com/moq-dev/bench/pull/20) leaked host
candidates in 54/72 server offers before patching generated SDP), left profile
`[[steps]]` anchored to shaper bind time rather than media/steady-state start,
and exposed `bench.moq.dev` to neutrality criticism for benchmarking WebRTC
through MoQ's own userspace proxy. On 2026-12-20 the maintainer shifted Voice AI
([moq-dev/bench#31](https://github.com/moq-dev/bench/pull/31)) to uniform
two-netns `veth` + Linux `tc netem` for both UDP and TCP.

Decided 2026-12-20 (afk, `/quest-afk`, held for `/quest-back`):

- ✅ Standardize `m0` runner and all 9 adapters on unprivileged Linux two-netns
  `veth` + `tc netem` (`--role impaired|peer` across `10.231.0.1/29` <->
  `10.231.0.2/29`) and drop `moq-shaper` from `m0` runner/adapters (keeping
  `moq-shaper` in `moq-dev/moq` for MoQ's own cross-platform tests; rejected:
  maintaining dual two-netns + loopback-`moq-shaper` networking code paths
  across all 9 adapters for non-publishable macOS runs).
- ✅ Enforce namespace isolation structurally in the runner by spawning two role
  processes (`--role impaired` inside `ns-impaired` on `10.231.0.1`, and
  `--role peer` inside `ns-peer` on `10.231.0.2`) with a shared `--control-dir`
  for out-of-band signaling (`AF_UNIX`/files) and `origin.json`, rather than
  trusting an adapter to call `ip netns exec` itself.
- ✅ Preserve deterministic 3-seed impairment (`SEEDS = (1, 2, 3)`) by mapping
  each profile's `seed` directly onto `tc netem ... seed <n>` (supported by
  Linux kernel and `iproute2` >= 6.7), requiring kernel/`iproute2` >= 6.7 on
  the benchmark host and recording `seed` in `impairment.report.json`.

Implementation steps:

- **Shared Linux two-netns `veth` + `tc` impairment core (`runner/netns.py`):**
  - Extract or build a single reusable unprivileged namespace + `veth` + `tc`
    module (`unshare -Urnp` with private `/run/netns`, `/sys`, and PID reaping),
    sharing or unifying with `runner/voice/network.py` if
    [moq-dev/bench#31](https://github.com/moq-dev/bench/pull/31) has landed so
    `m0` and Voice AI do not maintain duplicate netns/netem code.
  - Configure `veth-a` (`10.231.0.1/29`) in `ns-impaired` and `veth-b`
    (`10.231.0.2/29`) in `ns-peer`, with each namespace's `lo` isolated so
    neither loopback nor host interfaces can bridge the two namespaces.
  - Map every `profiles/epoch-1/` field faithfully onto Linux `tc` without
    silently ignoring any parameter:
    - `seed`: pass `seed <n>` directly to `tc netem` (requiring Linux kernel
      and `iproute2` >= 6.7; pin `iproute2` on Linux in `flake.nix` if needed
      and fail loud if `tc netem` rejects `seed`).
    - `delay`, `jitter` + `jitter_model = "gaussian"` (`distribution normal`),
      `loss`, `batch` (`slot <window> <window> packets <count>`).
    - `rate.bits_per_second`, `rate.queue`, `rate.burst`: configure byte- and
      duration-faithful shaping (`netem` or `tbf`+`netem`) and apply dynamic
      `[[steps]]` transitions via in-place `tc qdisc change` so in-flight
      packets and bufferbloat queues are **never flushed** across rate steps.
  - On `clean` (`near-zero`), leave `veth-a` / `veth-b` unimpaired (`delay 0ms`
    or clean pass-through) while still collecting kernel `ip -j -s link` /
    `tc -j -s qdisc` counters.
- **Two-role `m0` adapter contract & step anchoring (`runner/transport.py`,
  `runner/bundle.py`, `runner/README.md`, `AGENTS.md`):**
  - Update `AGENTS.md` Anti-Tamper Rules 2 and 6 and `runner/README.md` to
    specify Linux two-netns `veth` + `tc netem` and unified
    `impairment.report.json` (`backend: "linux-netem"`) in place of
    `shaper.report.json` for `m0`.
  - Replace `--shaper-addr -` in `runner/transport.py` with runner-enforced
    two-role launch:
    - `--role peer` (in `ns-peer`, `--local-ip 10.231.0.2`,
      `--peer-ip 10.231.0.1`): hosts the unimpaired peer — or, for SFU/relay
      adapters, the SFU/relay bound on `10.231.0.2` plus the unimpaired peer
      connecting over `ns-peer`'s clean loopback `127.0.0.1`.
    - `--role impaired` (in `ns-impaired`, `--local-ip 10.231.0.1`,
      `--peer-ip 10.231.0.2`): hosts the impaired sender (`mode=sender`) or
      impaired receiver (`mode=receiver`).
    - Both roles receive `--mode sender|receiver`, `--control-dir` (shared
      temp dir for out-of-band SDP/control exchange and Unix sockets so
      signaling/CDP never touch the impaired `veth` unless inherent to the
      protocol), media paths (`--input-video`/`--input-audio` on the sending
      role; `--output-video`/`--output-audio`/`--timestamps-out` on the
      receiving role), and role manifest paths (`--manifest-out`). Do **not**
      pass `--warmup-s` to adapters: adapters treat the full stamped input as
      an opaque black box and never learn where the scored window starts.
  - Anchor `[[steps]]` transitions to runtime media start + `warmup_s`:
    - The sending role writes `origin.json` (`{"origin_ms": ...}`) into
      `--control-dir` immediately as frame 0 begins playing (cross-checked
      against `timestamps.json["origin_ms"]` after capture).
    - Stationary profiles (`3g`, `lossy-wifi`, `low-bw`) activate their steady
      impairment before launch so startup and steady-state both run under the
      stationary path; dynamic profiles (`cellular-*`, `av-bloat`,
      `av-staircase`, `bw-drop`) activate baseline `[up]`/`[down]` params before
      launch and apply every `[[steps]]` entry at `origin_ms + warmup_s * 1000
      + step.at_ms`.
  - Emit `impairment.report.json` containing `backend: "linux-netem"`,
    `profile`, `seed` (verified against the cell's seeded `profile.toml`), raw
    `ip -j -s link` and `tc -j -s qdisc` start/step/end snapshots, directional
    kernel bytes (`up.bytes`, `down.bytes`), observed vs scheduled step
    timestamps, and the anti-bypass verdict:
    - Require `up.bytes > 0` and `down.bytes > 0`,
    - Require impaired-direction kernel bytes `>= 50%` of runtime-observed
      `adapter.json["encoded_bytes"][direction]`,
    - Require every configured `[[steps]]` transition applied while traffic was
      flowing (fail loud if the adapter exits before all steps complete),
    - Require runtime-observed `adapter.json` `ice_pair`/`hop` endpoints to
      match `10.231.0.1:<port>` and `10.231.0.2:<port>` (still allowing
      WebTransport to omit `hop.local` while requiring `hop.remote` on
      `10.231.0.2:<port>`).
  - Replace `shaper.report.json` with `impairment.report.json` in
    `runner/bundle.py` `TRANSPORT` and evidence fingerprinting.
- **Migrate already-landed `m0` adapters (`adapters/webrtc-pion-p2p/`,
  `adapters/webrtc-str0m-p2p/`):**
  - Update both adapters to implement `--role impaired|peer` + `--local-ip` /
    `--peer-ip` + `--control-dir` (exchanging SDP via `--control-dir` files and
    writing `origin.json` on the sending role), **deleting** their loopback
    SDP candidate-rewriting and peer-reflexive hacks so stock ICE negotiates
    `10.231.0.1` <-> `10.231.0.2` directly.
  - Update `adapters/webrtc-pion-p2p/test_adapter.py`, `README.md`s, and run
    live Linux Clean + `low-bw` + `cellular-step` smoke checks on both adapters.
- **Unit & real-netns integration tests (`runner/test_runner.py`):**
  - Run real unprivileged two-netns UDP/TCP fixtures through `runner.transport`
    verifying:
    - Structural isolation (attempting to reach `127.0.0.1` across namespaces
      fails),
    - Directional `>= 50%` byte-floor enforcement and `< 50%` bypass rejection,
    - Wrong-IP `ice_pair`/`hop` rejection,
    - Non-flushing `tc qdisc change` step transitions (prove queued packets in a
      rate-limited bufferbloat qdisc survive a step rate drop and emerge rather
      than being flushed),
    - Deterministic `tc netem seed <n>` propagation (verify the configured seed
      is accepted by `tc netem` and recorded in `impairment.report.json`, and
      reject mismatched profile/seed metadata),
    - Missing-step / early-exit rejection and `origin.json` vs
      `timestamps.json["origin_ms"]` mismatch rejection.

## Hosts

- linux - unprivileged two-netns `veth` + `tc netem`/`tbf` and `ip -j -s link` verification require Linux network namespaces

## Required

- [Uniform warmup prefix, steady-state grading window, and startup metrics](/quest/m0/netem-warmup/steady-state-grader.md) - provides `POLICY["warmup_s"]`, `timestamps.json` schema, and steady-state step anchoring offsets

## Related

- [moq-dev/bench#31](https://github.com/moq-dev/bench/pull/31) - Voice AI uniform Linux two-netns `veth` + `tc netem` harness (share `runner/netns.py` core)
- [moq-dev/bench#19](https://github.com/moq-dev/bench/pull/19) - MoQ JS Relay adapter to adopt two-netns contract
- [moq-dev/bench#20](https://github.com/moq-dev/bench/pull/20) - LiveKit SFU adapter to adopt two-netns contract
- [moq-dev/bench#22](https://github.com/moq-dev/bench/pull/22) - Chrome P2P adapter to adopt two-netns contract
- [moq-dev/bench#24](https://github.com/moq-dev/bench/pull/24) - mediasoup SFU adapter to adopt two-netns contract
