# [M] Surface per-role CPU and RSS metrics from host.jsonl

## Goal

Attribute `host.jsonl` process samples across the capture PID namespace boundary
into disjoint `server` (`moq-relay`, `livekit-server`, `mediasoup-worker`),
`sender`/`caller`, and `receiver`/`agent` roles, aggregate scored-window
CPU-seconds/second and peak RSS into `run.json` for both A/V and Voice, and
display them neutrally on `bench.moq.dev`.

## Plan

Decided 2026-12-25 (maintainer, `/quest-plan`):

- ✅ Gate both the A/V and Voice epoch-1 launches on surfacing per-role
  server/client CPU and peak RSS in `run.json` so relay/SFU efficiency is
  visible alongside media transport metrics from day one (rejected: leave
  `host.jsonl` as an unparsed raw download only).
- ✅ Keep `link.bitrate_bps` (kernel-counted identically across every stack) as
  the sole cross-stack wire-rate metric; do not compute a ratio against
  `encoded_bytes`, whose definition differs per stack (`publish/README.md`,
  `site/src/lib/files.ts`).

Implementation steps:

1. **Record capture-namespace PIDs and host ancestry during captures**:
   - `runner/netns.py` starts every capture inside `unshare --pid --fork`, so
     PIDs observed by `runner/transport.py`, `runner/voice/network.py`, and
     adapters live in the capture's inner PID namespace while
     `runner/host.py:sample()` runs in the host PID namespace.
   - In `runner/host.py:sample()`, add `ppid=proc.ppid()` inside
     `with proc.oneshot():` and read `/proc/<pid>/status`'s `NSpid:` line to
     record `ns_pid` (the capture-namespace PID at index 1 when
     `len(nspids) >= 2`, else `None`) alongside `pid` and `ppid` in
     `host.jsonl`. Keep both fields in
     [simplify-host-monitor](/quest/m0/simplify-host-monitor.md).
   - Record capture-namespace root PIDs in `impairment.json`
     (`pids: {"impaired": ..., "peer": ...}` in `runner/transport.py`) and
     `backend.json` (`pids: {"caller": ..., "agent": ...}` in
     `runner/voice/network.py`).
   - Record live capture-namespace `server_pid` in the peer/agent manifest
     (`adapter.json`) for every server-hosting adapter (`moq-native-relay`,
     `moq-js-relay`, `webrtc-livekit-sfu`, `webrtc-mediasoup-sfu`,
     `voice-moq-native`, `voice-moq-js`, `voice-webrtc-livekit`).

2. **Aggregate scored-window per-role CPU and RSS in `publish/`**:
   - Add a shared parser in `publish/` that resolves the capture-namespace root
     PIDs (`impaired`/`peer` or `caller`/`agent`, plus optional `server_pid`)
     to host PIDs via `ns_pid` in `host.jsonl`, then walks host `(pid, ppid)`
     per snapshot to partition sampled processes into disjoint `server`,
     `sender`/`caller`, and `receiver`/`agent` subtrees (subtracting the
     `server` subtree from the hosting peer/agent subtree so server and client
     usage are never double-counted, and failing if an expected root PID never
     appears in `host.jsonl`).
   - For A/V (`publish/run.py`), slice `host.jsonl` to the scored window
     (`[origin_ms + warmup_s*1000, origin_ms + (warmup_s + duration_s)*1000]`)
     and compute per-role `cpu_per_s` (delta CPU seconds divided by elapsed
     wall seconds, accounting for short-lived child processes via cumulative
     per-PID totals) and `peak_rss_mb`.
   - For Voice (`publish/voice.py`), compute the same per-role `cpu_per_s` and
     `peak_rss_mb` across the active call window from `host.jsonl`.
   - Register these neutral efficiency metrics (`better: "none"`) in
     `publish/catalog.json`, `publish/voice.json`, `publish/synthetic.py`, and
     `publish/synthetic_voice.py` (with `server` metrics `null` / omitted on
     direct topologies that run no relay or SFU).

3. **Display per-role resources on `bench.moq.dev`**:
   - Update `site/src/lib/data.ts`, `site/src/lib/views.ts`,
     `site/src/lib/voice/run.ts`, and `site/src/lib/readout.ts` (format `MB`
     and CPU cores cleanly).
   - Render a neutral "Resources" table on scenario pages
     (`site/src/pages/[suite]/[scenario]/index.astro`,
     `site/src/pages/voice/[scenario]/index.astro`) and in the "What ran"
     evidence summary on cell pages without heat shading (`AGENTS.md` Rule 7).

4. **Verify**:
   - Add unit tests in `runner/test_runner.py` and `runner/test_voice.py`
     (verifying `ns_pid` inside a real `unshare --pid --fork` namespace joins
     with `pids` and `server_pid`), `publish/test_publish.py` (disjoint
     `server` vs `peer` subtree attribution, scored-window slicing, short-lived
     child PID accounting, and missing-root failure), and `site/test/`.
   - Run `just check` and `just ci`.

## Hosts

- linux - `unshare --pid` `NSpid` join and netem tests run on Linux

## Related

- [Replace the 400 Hz schedstat profiler in runner/host.py with a 1 Hz monitor](/quest/m0/simplify-host-monitor.md) - must preserve `ppid` and `ns_pid` in `host.jsonl` per-process entries
- [Publish the first A/V run and launch bench.moq.dev](/quest/m1/site-and-schedule.md) - gated on this metric surface
- [Publish the first Voice run on bench.moq.dev/voice](/quest/m2/voice-site-and-schedule.md) - gated on this metric surface
- [Rehearse the full voice-epoch-1 matrix on the runner](/quest/m2/voice-harness/epoch-1-verify.md) - exercises this metric surface before Voice launch
