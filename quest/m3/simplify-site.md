# [M] Simplify site architecture by unifying Astro srcDir trees and timeline scrubbers

## Goal

Collapse `site/astro.config.ts`'s 3-`srcDir` split into one normal Astro `src/`
tree and unify the duplicated A/V and Voice interactive timeline scrubbers
while preserving all visual components, working `trends/` pages, and local
synthetic previews.

## Plan

Decided 2026-12-24 (maintainer, `/quest-plan`):

- ✅ Collapse `site/src/` + `site/src/voice/` + `site/src/empty/` into one
  unified Astro tree and merge the duplicated interactive SVG scrubbers
  (`site/src/scripts/timeline.ts` and `site/src/voice/scripts/delay.ts`)
  (rejected: keep the 3-`srcDir` split and duplicated scrubber scripts as-is).
- ✅ Keep what is genuinely useful rather than cutting LoC for its own sake:
  - Retain the finished, tested `trends/` pages, JSON routes, and
    `site/src/scripts/trends.ts` (monthly cron runs start right after the
    `2027-01-05` launch, so trends gain real multi-run data on `2027-02-01`;
    hide the Trends nav link while a suite has fewer than two runs instead of
    deleting and rewriting it).
  - Retain all core human-facing visual components (`Matrix.astro`,
    `Tradeoff.astro`, `Pareto.astro`, `Words.astro`, `Channels.astro`, synced
    video/audio scrubbing), `llms.txt`, Cloudflare R2 `worker/index.ts`, and
    `publish/synthetic.py` + `publish/synthetic_voice.py` so local visual
    development and CI page tests keep working without a 10-hour live capture.

Implementation steps:

- Replace `site/astro.config.ts`'s dynamic `srcDir` + `injectRoute` workaround
  with one `src/pages/` tree that cleanly handles A/V-only, Voice-only, both,
  or zero published runs, removing duplicate `404.astro`, `index.astro`,
  `llms.txt.ts`, `data.astro`, and `site/src/empty/`.
- Hide the Trends navigation link for a suite until it has at least two runs
  while keeping the `/trends/` and `/voice/trends/` routes and tests intact.
- Extract one shared interactive chart/media-scrubber controller in
  `site/src/scripts/` (handling `ResizeObserver`, pointer/keyboard scrubbing,
  tooltip positioning, `timeupdate` media sync, fetch/retry caching, and
  accessible table rendering) used by both A/V `Timeline.astro` and Voice
  `Delay.astro`.
- Deduplicate overlapping CSS rules across `global.css` and component styles
  without degrading desktop or mobile layout.
- Run `just check` (including `site/test/run` and `publish.test_publish`).
