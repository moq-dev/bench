# [S] Render A/V latency-budget frontiers on bench.moq.dev

## Goal

Group swept A/V Epoch 2 latency-budget variants (`av-bloat-interactive`,
`av-bloat-game-stream`, `av-bloat-live-2s`) onto the parent `av-bloat` scenario
page in `site/` and plot neutral per-stack latency-vs-freeze and
bitrate-vs-VMAF frontier curves across budgets alongside default `av-bloat`,
`moq-js-ws`, `hls-ll`, and `hls-classic`, while keeping every swept cell's
detail/MP4 evidence page reachable and retained Epoch 1 rendering unchanged.

## Plan

Decided 2026-12-29 (maintainer, `/quest-plan`):

- ✅ Plot swept `av-bloat` latency budgets (`interactive` max 250 ms,
  `game-stream` 200–1000 ms, `live-2s` 500–2000 ms) together on `av-bloat`'s
  trade-off frontier rather than isolating them on disconnected scenario pages
  (following Voice's `tests()` / `settings()` pattern and `VISION.md`'s
  latency-vs-quality frontier goal).

Implementation steps:

- **Group swept scenarios in `site/src/lib/`**:
  - Update `site/src/lib/data.ts` to type optional `base_scenario`, `preset`,
    `min_latency_ms`, and `max_latency_ms` fields on A/V `Scenario` entries
    (preserving retained Epoch 1 `run.json` parsing without those fields).
  - Add parent-scenario grouping helpers in `site/src/lib/views.ts` and
    `site/src/lib/video.ts` (`networks(run)`, mirroring `tests()` / `settings()`
    in `site/src/lib/voice/run.ts`) so `/video/` (`Video.astro`'s `Choice`
    pills, `Row` lines, and `Faces` grid) shows `av-bloat` once while surfacing
    its swept budget tiers inside the scenario page, and still generating direct
    routes for each swept cell's detail view, timeline, raw JSON, and
    side-by-side MP4.
- **Plot neutral per-stack frontier curves in `site/src/components/AvTradeoff.astro`**:
  - When a scenario has swept budget variants, render all measured budgets for
    each adapter (default + any supported `interactive`, `game-stream`,
    `live-2s` cells) on the shared `Video delay vs. frozen picture` and
    `Delivered bitrate vs. VMAF` plots.
  - Connect each adapter's medoid points across budgets with a thin
    protocol-colored polyline ordered by latency budget, adding concise
    collision-avoiding stack and budget labels (`interactive`, `game-stream`,
    `live-2s`) alongside subtle individual seed dots (preserved by `m5`'s
    subsequent `redesign-av-scenario-and-compare.md`), summarizing budgets via
    `budgetFacts()` in tooltips, and retaining lowest-coverage annotations and
    paired freeze/offered bitrate context (`AGENTS.md` Rules 6–7; zero opaque
    composite rankings).
  - Ensure stock single-point rows (`hls-ll`, `hls-classic`, and WebRTC on
    un-swept budgets) render cleanly on the same axes without cluttering labels.
- **Scenario detail tables & budget switcher**:
  - On `site/src/pages/[suite]/[scenario]/`, show a clean budget selector or
    grouped rows comparing each adapter's default and swept budgets side by side
    with links into each cell's playable MP4 and `adapter.json` /
    `impairment.report.json`.
- **Tests & validation**:
  - Add tests in `site/test/data.test.ts`, `site/test/lib.test.ts`, and
    `site/test/pages.test.ts` covering both retained Epoch 1 fixtures and
    staged Epoch 2 synthetic fixtures with swept `av-bloat` budgets (confirming
    frontier polylines, paired coverage/freeze readouts, and working cell links).
  - Run `just check` and `just ci`.

## Required

- [Wire MoQ bounded auto delay and add A/V Epoch 2 latency-budget sweeps](/quest/m4/av-epoch-2-latency-budget-sweeps.md) - defines the Epoch 2 swept `run.json` metadata and synthetic fixtures

## Related

- [Verify Epoch 2 HLS, QMux WebSocket, latency budgets, and TCP bufferbloat](/quest/m4/verify-epoch-2-hls-ws-and-bundle.md) - end-to-end Epoch 2 site build and cutover
- [Redesign A/V scenario, cell, and comparator pages to match the new overview](/quest/m5/redesign-av-scenario-and-compare.md) - subsequent `m5` site redesign preserves these Epoch 2 frontier polylines and stack labels
