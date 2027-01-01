# [M] Redesign A/V scenario, cell, and comparator pages with inline video and frame galleries

## Goal

Turn A/V scenario pages (`/[suite]/[scenario]/`), cell pages
(`/[suite]/[scenario]/[mode]/[adapter]/`), and the synchronized comparator
(`/[suite]/[scenario]/compare/`) from 46-metric spreadsheet walls into
media-first pages where humans immediately see frame stills, watch
side-by-side Received video at full size, read directly labeled trade-off
charts, and expand full 46-metric tables and methodology cards on demand.

Boundaries:

- Keep every metric, seed value, paired companion, methodology card,
  reproduce command, and raw JSON file intact and reachable on the page
  (folded into `<details>` drawers rather than deleted).
- Keep `AvTradeoff.astro` cleanly extensible for Epoch 2 swept `av-bloat`
  latency-budget polylines owned by
  [Render A/V latency-budget frontiers on bench.moq.dev](/quest/m4/av-latency-frontier-site.md).

## Plan

Decided 2026-12-31 (maintainer, `/quest-plan` from live `bench.moq.dev` audit):

- ✅ Put visual frame galleries and inline playable video (with real poster
  stills) at the top of every A/V scenario page, and fold the 8-table
  46-metric breakdown and methodology cards behind expandable `<details>`
  drawers (rejected: keeping 0 images/videos on scenario pages and dumping 197
  KB of unfolded tables above the fold).
- ✅ Default `/compare/` to a 2× larger **Received A vs. Received B** cropped
  16:9 layout (with a `"Show reference alongside"` toggle) instead of squishing
  two 32:9 double-source clips side by side.

Implementation steps:

- **Scenario page media gallery & progressive disclosure
  (`site/src/pages/[suite]/[scenario]/index.astro`)**:
  - Directly under the scenario header and `Capacity` curve, add a **See &
    watch what happened** visual gallery reusing `AvClipCard.astro` (from
    `redesign-av-home-for-humans.md`):
    - Include a `Sending` / `Receiving` mode switcher when both modes exist,
      and a `Protocol leads` / `All stacks` filter.
    - Each card shows `worst.webp` / `strip.webp` stills, the plain-English
      worst-moment badge, click-to-play inline video (`poster.webp` ->
      `comparison.mp4`), 4 headline numbers (shading only objective
      completeness/interruption), and a direct `"Compare"` link into
      `/${suite}/${name}/compare/?a=${adapter}&mode=${mode}`.
  - Add a compact **Headline scorecard table** showing 6 human-scannable
    metrics per stack (Video delay p95, Frozen %, Picture quality VMAF, Sound
    received %, Voice quality ViSQOL, Lip sync p50) shading only objective
    completeness/interruption (`Frozen %`, `Sound received %`), keeping
    subjective trade-offs neutral with inline shortfall badges on degraded
    delivery and paired tooltips (`AGENTS.md` Rules 6–7).
  - Fold the full multi-table 46-metric `Numbers.astro` (dot strips, seed
    ranges, paired companions, resources), `MethodCards.astro`, and
    `Notes.astro` into cleanly labeled `<details>` drawers (`"All metrics &
    seed spreads"`, `"Stack setup & methodology"`, `"What is not equal"`),
    keeping all underlying markup and data verifiable in the built HTML.
- **Directly labeled scatter plots (`site/src/components/AvTradeoff.astro`)**:
  - Add collision-avoiding **stack name labels** directly beside each stack's
    medoid point (using short readable names and subtle leader lines) so a
    human can tell stacks apart at a glance without hovering every dot.
  - Keep subtle individual seed dots, lowest-coverage annotations on VMAF,
    outage lane, full paired hover tooltips, and any Epoch 2 swept latency-budget
    polylines from [Render A/V latency-budget frontiers on bench.moq.dev](/quest/m4/av-latency-frontier-site.md).
- **Full-size Received-vs-Received comparator
  (`site/src/pages/[suite]/[scenario]/compare.astro`,
  `site/src/scripts/comparator.ts`)**:
  - Default both `<video>` players to a cropped `16:9` frame showing the
    **Received right half** of `comparison.mp4` (`640×360` at 2× display width
    instead of squished `32:9` double-source video), with a clean `"Show
    reference (Source | Received)"` checkbox toggle that switches back to the
    full `32:9` view smoothly.
  - Look up posters strictly by `(cellPath, selectedSeed)` via
    `avPreview(run, path, seed)`: set `poster` on each `<video>` only when the
    selected seed has a matching `poster.webp` (clearing `poster` and using
    `preload="metadata"` whenever the user switches to a non-representative
    seed so no video ever shows another seed's still).
  - Render a compact **A vs. B 4-metric headline strip** (Delay, Frozen, VMAF,
    Audio) above/beside the pair that updates dynamically as the user switches
    Stack A, Stack B, mode, or seed, including the same inline degraded-delivery
    shortfall badges on VMAF/Audio whenever frames received, freezes, audio
    coverage, or silence cross their degradation floor (`AGENTS.md` Rule 6).
- **Streamlined A/V cell page
  (`site/src/pages/[suite]/[scenario]/[mode]/[adapter].astro`)**:
  - Add a compact **4-number Hero Scorecard** (shading only objective
    completeness/interruption, neutral latency/VMAF with inline shortfall flags)
    and the **worst-moment still + 4-frame filmstrip** (explicitly labeled with
    its seed number, shown for the matching representative seed via
    `avPreview(run, at.path, seed)`).
  - Set `poster={preview.poster}` on a seed's `<video>` **only when
    `avPreview(run, at.path, seed)` exists for that exact seed**; leave other
    seeds without a cross-seed poster (`preload="metadata"`).
  - Keep the interactive `Timeline` scrubber open beneath the video and keep
    the one-command `Reproduce` card visible; fold the 46-row `Every seed`
    table and `What ran` evidence/JSON dump into `<details>` blocks.
- **Tests & documentation**:
  - Update `site/test/pages.test.ts` (and `site/test/scripts.test.ts` if
    needed) to verify scenario galleries render stills/filmstrips & posters
    strictly matching their seed, `AvTradeoff.astro` labels every plotted
    stack, `/compare/` defaults to cropped received playback with a reference
    toggle and summary strip (and clears `poster` on seeds without a matching
    preview), cell videos only carry a `poster` matching their own seed, and
    all 46 metrics + paired companions + methodology cards remain present
    inside their `<details>` drawers.
  - Update `site/README.md` to document the scenario gallery, labeled
    trade-offs, and comparator view mode.
  - Run `just check` and `just site`.

## Required

- [Generate media preview stills and audio waveforms for site builds](/quest/m5/generate-site-media-previews.md) - supplies `poster.webp`, `worst.webp`, and `strip.webp` assets
- [Redesign A/V home page with visual hero, human scorecard, and objective completeness cues](/quest/m5/redesign-av-home-for-humans.md) - supplies `AvClipCard.astro` and the shared `heat.ts` objective completeness scale

## Related

- [Render A/V latency-budget frontiers on bench.moq.dev](/quest/m4/av-latency-frontier-site.md) - extends the labeled `AvTradeoff.astro` plots and scenario page with Epoch 2 swept latency budgets
- [Redesign Voice AI pages with audio waveforms, curated overview, and simpler bars](/quest/m5/redesign-voice-pages-for-humans.md) - sibling Voice scenario and cell page redesign
