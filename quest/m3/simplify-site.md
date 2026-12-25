# [M] Simplify site architecture by removing premature trends and unifying A/V and Voice plumbing

## Goal

Remove the premature `trends/` subsystem, collapse `site/astro.config.ts`'s
3-`srcDir` split into one normal Astro `src/` tree, and unify the duplicated
A/V and Voice interactive timeline scrubbers while preserving every live visual
component and local synthetic preview workflow.

## Plan

Decided 2026-12-24 (maintainer, `/quest-plan`):

- ✅ Delete premature `trends/` (~680 LoC) until at least two comparable
  published runs exist, collapse `site/src/` + `site/src/voice/` +
  `site/src/empty/` into one unified Astro tree, and merge the duplicated
  interactive SVG scrubbers (`site/src/scripts/timeline.ts` and
  `site/src/voice/scripts/delay.ts`) (rejected: keep `site/` as-is).
- ✅ Keep what is genuinely useful rather than cutting LoC for its own sake:
  preserve all core human-facing visual components (`Matrix.astro`,
  `Tradeoff.astro`, `Pareto.astro`, `Words.astro`, `Channels.astro`, synced
  video/audio scrubbing), `llms.txt`, Cloudflare R2 `worker/index.ts`, and
  `publish/synthetic.py` + `publish/synthetic_voice.py` so local visual
  development and CI page tests keep working without a 10-hour live capture
  (trim only unused multi-run trend fixtures in `synthetic*.py` / `site/test/`).

Implementation steps:

- Delete `site/src/scripts/trends.ts`, `site/src/components/Trends.astro`,
  `site/src/lib/trend.ts`, `site/src/pages/trends/`,
  `site/src/voice/pages/voice/trends/`, trend nav links, and trend-only tests.
- Replace `site/astro.config.ts`'s dynamic `srcDir` + `injectRoute` workaround
  with one `src/pages/` tree that conditionally renders A/V, Voice, both, or
  the empty placeholder cleanly, removing duplicate `404.astro`, `index.astro`,
  `llms.txt.ts`, `data.astro`, and `site/src/empty/`.
- Extract one shared interactive chart/media-scrubber controller in
  `site/src/scripts/` (handling `ResizeObserver`, pointer/keyboard scrubbing,
  tooltip positioning, `timeupdate` media sync, fetch/retry caching, and
  accessible table rendering) used by both A/V `Timeline.astro` and Voice
  `Delay.astro`.
- Deduplicate overlapping CSS rules across `global.css` and component styles
  without degrading desktop or mobile layout.
- Run `just check` (including `site/test/run` and `publish.test_publish`).
