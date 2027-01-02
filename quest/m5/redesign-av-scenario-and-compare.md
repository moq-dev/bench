# [M] Redesign A/V scenario, cell, and comparator pages to match the new overview

## Goal

Carry the hand-drawn style of `/video/` into the pages behind it
(`/[suite]/[scenario]/`, `/[suite]/[scenario]/[mode]/[adapter]/`, and
`/[suite]/[scenario]/compare/`): see what each stack drew, watch it at full
size, and read a few numbers, with every table one fold away.

Boundaries:

- Keep every metric, seed value, paired companion, methodology card, reproduce
  command, and raw file on the page, in a tooltip or a `<details>` drawer.
- Color only what was missing, frozen or silent. Delay, sharpness and the other
  trade-offs stay neutral (`AGENTS.md` Rule 7).
- Keep `AvTradeoff.astro` easy to extend with the swept budgets of
  [Render A/V latency-budget frontiers on bench.moq.dev](/quest/m4/av-latency-frontier-site.md).

## Plan

Decided 2027-01-01 (maintainer, from three rounds of mockups): few words, no
taglines, no film stills or filmstrips, and drawings in the style of moq.dev.
The overview shipped first. It supplies `Row.astro` (one call as a line),
`Faces.astro`, and the completeness scale in `site/src/lib/severity.ts`.

- **Scenario page:** lead with the overview's lines for this one network
  (via `site/src/lib/video.ts:watch()`, keeping the data source decoupled so
  `precomputed-visual-traces.md` swaps raw files for `traces.json` transparently),
  which play the call's video in place (`site/src/scripts/preview.ts`). Fold
  `Numbers.astro`, `MethodCards.astro`, and the notes into labeled `<details>`
  drawers.
- **Scatter plots (`AvTradeoff.astro`):** put each stack's short name beside its
  point, with leader lines where they would collide. Keep the seed dots, the
  coverage labels on VMAF, and the outage lane.
- **Comparator:** show only the received half of each video by default, twice as
  large as now, with a toggle for the source. Add delay, freeze, VMAF, and sound
  for A and B, which follow the chosen stack, mode, and seed.
- **Cell page:** four numbers with their shortfalls above the video. Keep the timeline scrubber and the reproduce command open, and fold the
  seed table and the evidence links.
- **Tests:** every stack in a plot has a label, the comparator's numbers follow
  its seed, and every metric is still in the page.
- Update `site/README.md`, then run `just check` and `just site`.

## Related

- [Precompute verified visual traces in publish and remove public HTTP scraping from site builds](/quest/m5/precomputed-visual-traces.md) - swaps `site/src/lib/video.ts:watch()` underneath from raw `timeline.jsonl` to precomputed `traces.json`
- [Render A/V latency-budget frontiers on bench.moq.dev](/quest/m4/av-latency-frontier-site.md) - adds Epoch 2's swept budgets to the labeled plots
- [Redesign Voice AI scenario and cell pages to match the new overview](/quest/m5/redesign-voice-pages-for-humans.md) - the same change for Voice
