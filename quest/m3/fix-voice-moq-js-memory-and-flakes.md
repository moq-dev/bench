# [S] Diagnose and fix voice-moq-js memory spikes and live test failures

## Goal

Profile and eliminate the root causes behind `voice-moq-js`'s 8.7 GiB p95 RAM
usage and 42.4% failure rate (69.2% on `azure-x64`) across
`adapters/voice-moq-js/`, bringing per-run memory in line with other browser
Voice rows (~2–3 GiB) and restoring deterministic green runs without adding
retries, sleeps, or looser assertions.

## Plan

Grounded in 7-day ClickHouse telemetry (`v_host_gate_runs`, 2026-12-28 audit):
`voice-moq-js` is the single largest CPU, RAM, and failure sink in the repo:
**528 runs, 224 failures (42.4% overall; 74/107 = 69.2% on `azure-x64`, 53/107 =
49.5% on `fedora`, 64/207 = 30.9% on `azure-arm`)**, **53,075 CPU-s (14.7
CPU-h)**, **63,527 wall-s (17.6 wall-h)**, and **p95 RAM 8.25–8.72 GiB (max
9.77 GiB)**—**4.3× more RAM than `voice-webrtc-chrome` (1.89 GiB)** even though
`voice-webrtc-chrome` launches two Chromium instances per call while
`voice-moq-js` launches only one. Memory spikes also trigger `quest gate` memory
waits (**9,702 s** on `fedora` and **5,698 s** on `desktop` in 7 days).

Settled decisions (2026-12-28, agent audit):

- ✅ Fix the root causes of memory retention and test failures directly in
  `adapters/voice-moq-js/` (streaming binary PCM instead of base64 JSON RPC,
  explicit resource cleanup, and root-cause fixing of the `azure-x64` failure
  mode) rather than papering over flakes with retries, timeouts, or lowered
  assertions (rejected: add test retries or widen assertion deltas).
- ✅ Keep `adapters/voice-moq-js/` strictly within `AGENTS.md` Rules 1–8 (no
  custom rate control, no weakened transport/audio/impairment evidence, and no
  new upstream-belonging media machinery). If profiling exposes a real leak or
  teardown crash in upstream `@moq/net` / `@moq/watch` / `@moq/web-transport`,
  reproduce it minimally and file an upstream `moq-dev/moq` issue with the exact
  repro alongside any valid harness-side fix.

Implementation steps:

- **Profile RSS and capture failure diagnostics on Linux (`azure-arm` &
  `azure-x64`)**:
  - Run `adapters/voice-moq-js/test_live.py` with per-process RSS sampling
    (`bun agent.js`, `synthesizer.js` worker, `libav.js` WASM, Chromium
    renderer/browser, Node `caller.mjs`, `moq-relay`) to quantify exactly which
    process drives the 8.7 GiB peak RSS across 4 concurrent calls.
  - Capture the exact stderr/stack traces from failing `voice-moq-js` runs on
    `azure-x64` (and `fedora` if distinct) to isolate every failure mode (e.g.,
    WebTransport teardown races, `synthesizer.ts` / `agent.ts` `process.exit(0)`
    races, `libav.js` OOM/WASM limits, `caller.mjs` / `page.js` `hush()` or
    `first_playout` timing races, or `moq-js-build` contention).
- **Eliminate avoidable PCM/buffer memory amplification in the harness**:
  - In `adapters/voice-moq-js/page.js` and `adapters/voice-moq-js/caller.mjs`,
    stream captured speaker PCM to Node via the local HTTP upload endpoint in
    `adapters/chromium/driver.mjs` (`uploads: { pcm: ... }`, matching the A/V
    browser driver) instead of retaining every `Int16Array` chunk in
    `speaker.blocks`, copying into a `Blob`, converting to `Uint8Array`,
    base64-encoding the entire clip, and serializing it back through Playwright
    `page.evaluate()` JSON RPC.
  - In `adapters/voice-moq-js/agent.ts`, stream decoded `Int16Array` uplink
    blocks incrementally to `config.pcm` instead of retaining all `blocks` in
    memory until `Buffer.concat(...)` at call end, and explicitly close
    `AudioEncoder`, `AudioDecoder`, `synthesizer` worker, and `Moq` producers on
    teardown.
- **Fix the root cause(s) of the 42% / 69% `azure-x64` failure rate**:
  - Address every harness/synchronization bug uncovered by profiling (without
    weakening any assertion in `adapters/voice-moq-js/test_live.py` or
    `runner/voice/contract.py`).
  - If an upstream `@moq/*` / `libav.js` / `@moq/web-transport` bug contributes
    to RSS or crashes, document the exact measured footprint and file a linked
    upstream issue in `moq-dev/moq`.
- **Validation**:
  - Measure peak RSS and pass rate across repeated runs of `voice-moq-js` on
    both `azure-arm` and `azure-x64`, confirming peak RSS drops materially
    (target: <= 3.5 GiB p95 for a full test run) and zero failures across
    consecutive runs.
  - Run `python3 -m unittest discover -v -s adapters/voice-moq-js`, `just check`,
    and `just ci`.

## Hosts

- linux - two-netns WebTransport, Chromium, and Bun profiling runs on Linux
- x86_64 - reproduce and verify the 69.2% `azure-x64` failure mode
- aarch64 - verify peak RSS reduction on `azure-arm`

## Related

- [Fix local MoQ flake override, versioned CLI metrics, and cached JS builds](/quest/m3/moq-override-and-js-build.md) - eliminates repeated uncached 210 MiB `moq-js-build` copies per `voice-moq-js` run
- [Scale live capture slots to host capacity and split browser vs. native pools](/quest/m3/scale-live-slots-and-split-pools.md) - unlocks higher concurrent browser test throughput once per-run memory is bounded
- [Narrow quest.toml cache scopes, align live test tiers, and drop duplicate Cargo release builds](/quest/m3/narrow-test-cache-and-tier-live-suites.md) - moves full 15-cell live matrix to gate tier while keeping unit tests in PR tier
- [Retire MoQ adapter log-regex scrapers and JS monkey-patches](/quest/m3/retire-moq-adapter-hacks.md) - upstream-gated cleanup of `voice-moq-js` monkey-patches
