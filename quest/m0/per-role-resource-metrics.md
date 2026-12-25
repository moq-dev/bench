# [M] Surface per-role CPU, RSS, and wire overhead from host.jsonl

## Goal

Attribute `host.jsonl` process samples deterministically by process-tree
ancestry into `server` (`moq-relay`, `livekit-server`, `mediasoup-worker`),
`sender`/`caller`, and `receiver`/`agent` roles, aggregate scored-window
CPU-seconds/second, peak RSS, and wire amplification into `run.json` for both
A/V and Voice, and display them neutrally on `bench.moq.dev`.

## Plan

Decided 2026-12-25 (maintainer, `/quest-plan`):

- ✅ Gate both the A/V and Voice epoch-1 launches on surfacing per-role
  server/client CPU, peak RSS, and wire overhead in `run.json` so relay/SFU
  efficiency is visible alongside media transport metrics from day one
  (rejected: leave `host.jsonl` as an unparsed raw download only).

Implementation steps:

1. **Record deterministic process-tree ancestry during captures**:
   - In `runner/host.py:sample()`, add `ppid=proc.ppid()` inside the existing
     `with proc.oneshot():` block (zero extra syscalls and compatible with
     [simplify-host-monitor](/quest/m0/simplify-host-monitor.md)).
   - Record root role PIDs in `impairment.json` (`pids: {"impaired": ..., "peer": ...}`
     in `runner/transport.py`) and `backend.json` (`pids: {"caller": ..., "agent": ...}`
     in `runner/voice/network.py`).
   - Record live `server_pid` in the peer/agent manifest (`adapter.json`) for
     every server-hosting adapter (`moq-native-relay`, `moq-js-relay`,
     `webrtc-livekit-sfu`, `webrtc-mediasoup-sfu`, `voice-moq-native`,
     `voice-moq-js`, `voice-webrtc-livekit`).

2. **Aggregate scored-window resource and wire-overhead metrics in `publish/`**:
   - Add a shared parser in `publish/` that walks `(pid, ppid)` per `host.jsonl`
     snapshot to partition every sampled process into disjoint `server`,
     `sender`/`caller`, and `receiver`/`agent` subtrees (subtracting the
     `server` subtree from the hosting peer/agent subtree so server and client
     usage are never double-counted).
   - For A/V (`publish/run.py`), slice `host.jsonl` to the scored window
     (`[origin_ms + warmup_s*1000, origin_ms + (warmup_s + duration_s)*1000]`)
     and compute per-role `cpu_per_s` (delta CPU seconds divided by elapsed
     wall seconds, accounting for short-lived child processes via peak/cumulative
     accounting per PID) and `peak_rss_mb`, plus `link.wire_amplification`
     (`impaired_bytes / encoded_bytes`, neutral `better: "none"`).
   - For Voice (`publish/voice.py`), compute the same per-role `cpu_per_s`,
     `peak_rss_mb`, and directional `wire_amplification` across the active call
     window from `host.jsonl` and `impairment.report.json`.
   - Document and register these neutral efficiency metrics (`better: "none"`)
     in `publish/catalog.json`, `publish/voice.json`, `publish/synthetic.py`,
     and `publish/synthetic_voice.py`.

3. **Display resource & wire efficiency on `bench.moq.dev`**:
   - Update `site/src/lib/data.ts`, `site/src/lib/views.ts`,
     `site/src/lib/voice/run.ts`, and `site/src/lib/readout.ts` (format `MB`,
     `cores`, and `×` ratios cleanly).
   - Render a neutral "Resources & wire overhead" table on scenario pages
     (`site/src/pages/[suite]/[scenario]/index.astro`,
     `site/src/pages/voice/[scenario]/index.astro`) and in the "What ran"
     evidence summary on cell pages without heat shading (`AGENTS.md` Rule 7).

4. **Verify**:
   - Add unit tests in `runner/test_runner.py` and `runner/test_voice.py`
     (`ppid` + root/server PID recording), `publish/test_publish.py` (disjoint
     `server` vs `peer` subtree attribution, scored-window slicing, short-lived
     child PID accounting, and wire amplification), and `site/test/`.
   - Run `just check` and `just ci`.

## Hosts

- linux - `runner` PID-tree and netem tests run on Linux

## Related

- [Replace the 400 Hz schedstat profiler in runner/host.py with a 1 Hz monitor](/quest/m0/simplify-host-monitor.md) - must preserve `ppid` in `host.jsonl` per-process entries
- [Publish the first A/V run and launch bench.moq.dev](/quest/m1/site-and-schedule.md) - gated on this metric surface
- [Publish the first Voice run on bench.moq.dev/voice](/quest/m2/voice-site-and-schedule.md) - gated on this metric surface
