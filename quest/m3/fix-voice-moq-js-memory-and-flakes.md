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

Settled decisions (2026-12-28, agent audit & review round 1):

- ✅ Profile per-process RSS and capture exact `azure-x64`/`fedora` failure
  traces first, then fix the actual measured memory driver and failure root
  cause(s) rather than guessing at harness-level buffer tweaks (e.g., 20 s of
  mono 48 kHz PCM16 is ~2 MB, negligible against an 8.7 GiB peak) or adding
  retries, sleeps, or looser assertions (rejected: pre-commit to PCM streaming
  before profiling; add test retries or widen assertion deltas).
- ✅ Keep `adapters/voice-moq-js/` strictly within `AGENTS.md` Rules 1–8 (no
  custom rate control, no weakened transport/audio/impairment evidence, and no
  new upstream-belonging media machinery). If profiling exposes a real leak,
  excessive WASM/allocator footprint, or teardown crash in upstream `@moq/net`,
  `@moq/watch`, `@moq/web-transport`, or `libav.js` / `bun build`, reproduce it
  minimally and file an upstream `moq-dev/moq` issue alongside any valid
  harness-side fix.

Implementation steps:

- **Profile RSS and capture failure diagnostics on Linux (`azure-arm` &
  `azure-x64`)**:
  - Run `adapters/voice-moq-js/test_live.py` (including its `built()` build
    phase) with per-process RSS sampling (`bun build` / `bench/browser/build.ts`,
    `bun agent.js`, `synthesizer.js` worker, `libav.js` WASM, Chromium
    renderer/browser, Node `caller.mjs`, `moq-relay`) to identify which exact
    process(es) and phase account for the 8.7 GiB peak RSS.
  - Capture the exact stderr, exit codes, and `evidence/` diagnostics from
    failing `voice-moq-js` runs on `azure-x64` (and `fedora` if distinct) to
    isolate every failure mode (e.g., WebTransport session/teardown races,
    `synthesizer.ts` / `agent.ts` `process.exit(0)` races, `libav.js` WASM
    memory/OOM limits, `caller.mjs` / `page.js` `hush()` or `first_playout`
    timing races, or `moq-js-build` contention).
- **Implement the profile-driven memory and reliability fixes**:
  - Apply the minimal fix targeting the measured RSS driver(s) in
    `adapters/voice-moq-js/` (or `adapters/moq-js-build` if build-phase memory
    dominates) and every harness/synchronization bug uncovered by the failure
    traces, without weakening any assertion in
    `adapters/voice-moq-js/test_live.py` or `runner/voice/contract.py`.
  - If an upstream `@moq/*` / `libav.js` / `@moq/web-transport` bug drives the
    RSS spike or crashes, record the minimal repro and per-process measurements
    in a new `moq-dev/moq` issue and link it in the PR `## Follow-ups` (or
    rewrite any remaining upstream-gated portion into a waiting quest if a full
    fix requires an upstream release).
- **Validation**:
  - Measure peak RSS and pass rate across repeated runs of `voice-moq-js` on
    both `azure-arm` and `azure-x64`, confirming peak RSS drops materially
    (target: <= 3.5 GiB p95 for a full test run unless blocked by a documented
    upstream issue) and zero failures across consecutive runs.
  - Run `python3 -m unittest discover -v -s adapters/voice-moq-js`, `just check`,
    and `just ci`.

## Hosts

- linux - two-netns WebTransport, Chromium, and Bun profiling runs on Linux
- x86_64 - reproduce and verify the 69.2% `azure-x64` failure mode
- aarch64 - verify peak RSS reduction on `azure-arm`

## Related

- [Scale live capture slots to host capacity and split browser vs. native pools](/quest/m3/scale-live-slots-and-split-pools.md) - unlocks higher concurrent browser test throughput once per-run memory is bounded
- [Narrow quest.toml cache scopes, serialize Cargo builds, and tier live suites](/quest/m3/narrow-test-cache-and-tier-live-suites.md) - coordinates `voice-moq-js` test tiering and cache scopes
- [Retire MoQ JS voice flush workaround and WebCodecs prototype monkey-patches](/quest/m3/retire-moq-js-flush-and-prototype-patches.md) - unblocked cleanup of `voice-moq-js` `hush()` and `.prototype` monkey-patches
- [Retire Symbol.for("@moq/watch/rendered") onto @moq/watch public PCM tap](/quest/m3/retire-moq-watch-rendered-symbol.md) - upstream-gated cleanup of `voice-moq-js` private-symbol reach-in
