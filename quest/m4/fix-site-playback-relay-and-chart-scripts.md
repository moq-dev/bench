# [S] Fix site playback-relay matrix layout, interactive chart scripts, and Epoch 2 site tests

## Goal

Fix receiver-only (`playback-relay`) matrix rendering and cell copy in `site/`
for A/V Epoch 2 playback arms (`moq-js-ws`, `hls-ll`, `hls-classic`), fix
isolated fresh-frame invisibility in interactive delay/lip-sync SVG plots and
failed-fetch stale state in `scrubber.ts`, update stale Epoch-1 test
assumptions, and add unit tests for interactive client scripts plus a staged
`BENCH_AV_EPOCH=2` site test.

## Plan

Decided 2026-12-31 (orchestrator, `/quest-plan` from repo-wide read-only bug
hunt):

- ✅ Fix `Matrix.astro` / `[adapter].astro` `playback-relay` layout and the
  `timeline.ts` / `comparator.ts` / `scrubber.ts` script bugs in a dedicated
  `m4` quest independent of `/quest/m4/av-latency-frontier-site.md` so
  `moq-js-ws` (already landed) and Epoch 2 `tcp-bloat` render and test cleanly
  without waiting on latency-budget frontier plots (rejected: folding client
  script bugs into the frontier quest).

Implementation steps:

- **Fix receiver-only (`playback-relay`) matrix & cell copy**:
  - In `site/src/components/Matrix.astro:24-27`, only merge both mode columns
    (`colspan=2`) when a single-mode cell represents a symmetric stack (e.g.,
    clean or P2P), never for a receiver-only `playback-relay` adapter
    (`modes=("receiver",)`). Render Sending as `Not measured` and place the
    measured cell strictly under Receiving.
  - In `site/src/pages/[suite]/[scenario]/[mode]/[adapter].astro:53`, do not
    print `This stack runs once. ${ONCE}` (`"both ends run the same program, so
    swapping them would repeat the test"`) for `playback-relay` rows; display
    accurate receiver-only playback copy instead.
- **Fix interactive SVG & scrubber client script bugs**:
  - In `site/src/scripts/timeline.ts:79` and
    `site/src/scripts/comparator.ts:71-76`, paint isolated fresh-frame points
    (`>= 250 ms` from neighbors) visibly (e.g., `<circle>` or degenerate `h1`
    segment matching `publish/report.py:242-246` and `site/src/scripts/delay.ts:44`)
    instead of bare SVG `M` commands that render nothing during stalls and
    low-FPS congestion.
  - In `site/src/scripts/scrubber.ts:115-119`, clear `shown`, `view`, and
    `twin` (e.g., `twin.replaceChildren()`, reset `shown = view = undefined`)
    inside the failed-fetch `catch` branch so a failed seed load never leaves
    the previous seed's table or `timeupdate` ARIA scrubber readout active.
- **Update stale Epoch-1 test assumptions & add client/Epoch-2 tests**:
  - Update `publish/test_publish.py:698` and `site/test/pages.test.ts:36` to
    include `"playback-relay"` alongside `("sfu", "relay")` for server
    resource expectations.
  - Update `site/test/pages.test.ts:79` so `dynamic` checks both
    `steps.length > 0` and `cross_traffic !== null` (matching `publish/run.py:209`
    for Epoch 2 `tcp-bloat`).
  - Add pure unit/DOM tests under `site/test/` for `site/src/scripts/timeline.ts`,
    `comparator.ts`, and `scrubber.ts` covering isolated `< 4 fps` fresh frames
    and failed seed timeline fetch cleanup.
  - Add a staged `BENCH_AV_EPOCH=2` site build/page verification test in
    `site/test/` exercising `moq-js-ws` (`playback-relay`) and `tcp-bloat`
    alongside retained Epoch 1 rendering.
- Run `just check` and `just ci`.

## Related

- [Render A/V latency-budget frontiers on bench.moq.dev](/quest/m4/av-latency-frontier-site.md) - sibling A/V Epoch 2 site work
- [Verify Epoch 2 HLS, QMux WebSocket, latency budgets, and TCP bufferbloat](/quest/m4/verify-epoch-2-hls-ws-and-bundle.md) - Epoch 2 rehearsal and cutover
