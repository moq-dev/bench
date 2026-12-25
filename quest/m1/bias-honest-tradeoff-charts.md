# [S] Plot real per-seed trade-off points, coverage annotations, and partial-outage markers

## Goal

Prevent 2D trade-off and Pareto charts on `bench.moq.dev` from synthesizing
non-existent cross-seed coordinates, hiding frame loss on quality plots, or
silently omitting stacks whose end-of-turn latency or video scores are `null`
due to dropped endings or partial outages.

## Plan

Decided 2026-12-25 (maintainer, `/quest-plan`):

- ✅ Replace independent per-metric `(median(X), median(Y))` coordinates on
  `site/src/components/AvTradeoff.astro` and
  `site/src/components/voice/Pareto.astro` with real per-seed `(x_i, y_i)`
  observations anchored to a medoid seed, visibly annotate
  `video.frames_received_pct` on `Bitrate used vs. VMAF`, and render explicit
  partial-outage / null-EoT markers on the SVG instead of dropping failing
  stacks from the chart (delegated maintainer decision).

Implementation steps:

1. **Anchor 2D plots to real per-seed observations and a medoid seed**:
   - Add a small shared helper under `site/src/lib/` that pairs each seed's
     real `(x_i, y_i)` values from `cell.seeds` (requiring both coordinates on
     the same seed, rather than taking `median(X)` from one seed and `median(Y)`
     from another) and selects the **medoid seed** (the real seed with minimal
     normalized L1 distance to `(median(X), median(Y))`, breaking ties
     deterministically by seed number).
   - Update `site/src/components/AvTradeoff.astro` and
     `site/src/components/voice/Pareto.astro` to render light per-seed dots
     connected to the highlighted medoid point (retaining full seed min–max
     details in tooltips and tables), and update figcaptions/ARIA labels so
     readers know every plotted dot is a real observed seed.

2. **Visibly pair `frames_received_pct` on `Bitrate used vs. VMAF`**:
   - On `AvTradeoff.astro`'s `Bitrate used vs. VMAF` panel, render a concise
     inline coverage label (e.g. `74%` or `98% rx`) next to plotted adapter
     points whenever `video.frames_received_pct < 100` (with collision-aware
     placement matching `Pareto.astro`'s `place()` helper) so `AGENTS.md`
     Rule 6's coverage-pairing requirement is visible on the chart itself
     without hovering.

3. **Render explicit partial-outage / null-EoT markers instead of dropping stacks**:
   - On `AvTradeoff.astro`, when a cell has `status === "ok"` but one or both
     axes are `null` (e.g. zero decoded frames / null VMAF / null latency),
     render an explicit marker in a clearly labeled right-edge/margin outage
     lane (showing `frames_received_pct` and `freeze_pct` in its label/tooltip)
     instead of silently dropping the stack from the SVG.
   - On `Pareto.astro`, when a budget point has `uplink.end_of_turn_ms === null`
     (such as a dropped utterance ending) while WER / entity accuracy exist,
     plot an explicit hollow/crossed marker on a labeled right-edge
     `"dropped ending"` lane at the point's actual WER / entity-accuracy height
     (showing `uplink.trailing_lost_ms` when present and `speech_coverage_pct`
     in the tooltip and summary), keeping failing stacks visible alongside
     complete turns.

4. **Verify**:
   - Add unit tests in `site/test/lib.test.ts` (medoid selection on correlated
     and anti-correlated bimodal seeds, deterministic tie-breaking, and partial
     seed handling) and `site/test/pages.test.ts` (verifying per-seed dots,
     visible `frames_received_pct` annotation on `Bitrate used vs. VMAF`, and
     explicit null-EoT / partial-outage SVG markers on synthetic A/V and Voice
     fixtures).
   - Run `just check` and `just ci`.

## Related

- [Publish the first A/V run and launch bench.moq.dev](/quest/m1/site-and-schedule.md) - gated on honest A/V trade-off plots before first publication
- [Publish the first Voice run on bench.moq.dev/voice](/quest/m2/voice-site-and-schedule.md) - gated on honest Voice Pareto plots and null-EoT markers before launch
- [Fix A/V freeze threshold, audio PLC/ViSQOL alignment, lip-sync tails, effective FPS, and 180p barcode](/quest/m0/bias-av-grader-and-barcode.md) - supplies updated A/V freeze and coverage scores
- [Fix Voice null-EoT on dropped endings, in-band WebRTC signaling, and adapter timing/contract parity](/quest/m0/bias-voice-timing-signaling-and-eot.md) - emits `uplink.end_of_turn_ms = null` and `uplink.trailing_lost_ms` on dropped endings
- [Generate static SVG charts, overlaid timelines, and summary reports in publish](/quest/m1/publish-static-reports.md) - should mirror the medoid per-seed points and outage/dropped-ending lane in static exported SVGs
