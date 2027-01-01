# [M] Redesign A/V home page with visual hero, human scorecard, and objective completeness cues

## Goal

Make the Video Calls landing pages (`/` and `/livetok-parity/`) immediately
digestible for a human visitor: open with a curated visual hero showing real
video stills, filmstrips, and click-to-play clips beside 4 clean headline
numbers; replace the 8-line-per-cell matrix with clean single-value headline
cells, objective completeness/interruption shading (freezes, missing frames,
missing sound, silence), a direction/stack switcher, and progressive disclosure
of full paired context and caveats.

Boundaries:

- Preserve all raw data rigor: `readout()` keeps returning mandatory paired
  companions, and hover/focus tooltips, detail pages, `run.json`, `summary.json`,
  `results.md`, and `llms.txt` keep full paired context and seed spreads per
  `AGENTS.md` Rule 6.
- Never introduce subjective latency/VMAF color-graded thresholds, an opaque
  composite score, or a "Winner" badge (`AGENTS.md` Rule 7).
- Leave A/V scenario, cell, and comparator page redesigns to
  [Redesign A/V scenario, cell, and comparator pages with inline video and frame galleries](/quest/m5/redesign-av-scenario-and-compare.md).

## Plan

Decided 2026-12-31 (maintainer, `/quest-plan` from live `bench.moq.dev` audit):

- ✅ Lead `/` and suite home pages with a curated visual hero (flagship
  impaired scenario, protocol leads, real images + click-to-play video + 4
  headline numbers) and a one-click toggle between protocol leads and all
  stacks (rejected: dumping every stack/scenario into a raw matrix at the top;
  creating a separate landing page away from results).
- ✅ Show clean single headline numbers in the overview matrix while moving seed
  ranges, paired coverage/bitrate/copy counts, and methodology caveats into
  tooltips, `<details>` drawers, and drill-down pages (rejected: keeping 6–8
  inline lines per cell; inventing a single composite grade).
- ✅ Decided 2027-01-01 (maintainer, 24h audit): keep heat shading strictly for
  objective delivery completeness and interruption (`video.frames_received_pct`,
  `video.freeze_pct`, `audio.audio_coverage_pct`, `audio.silence_pct`, outages)
  and keep subjective trade-offs (latency, VMAF, ViSQOL, lip sync, recovery,
  bitrate) neutral, while retaining inline degraded-delivery shortfall badges on
  overview cells (rejected: arbitrary red/green thresholds on latency or VMAF
  that conflict with multi-budget Epoch 2 sweeps and invite hostile-reviewer
  bias attacks).

Implementation steps:

- **Objective completeness & interruption shading (`site/src/lib/heat.ts`,
  `site/src/styles/global.css`)**:
  - Keep `heat.ts` strictly on objective delivery completeness and interruption
    metrics (`video.frames_received_pct`, `video.freeze_pct`,
    `audio.audio_coverage_pct`, `audio.silence_pct`). Add `video.freeze_pct`
    shading via a site-side key list in `heat.ts` (do **not** flip
    `objective = true` in published `profiles/av/schema.toml`, so immutable
    Epoch 1 runs light up immediately and `publish/diff.py`'s completeness
    section stays unchanged), and update stale neutral-freeze copy in
    `site/src/lib/heat.ts`, `site/src/components/Suite.astro`,
    `site/src/lib/files.ts`, and `site/README.md`.
  - Keep subjective trade-offs (`video.latency_ms.p95`, `audio.latency_ms.p95`,
    `video.vmaf.mean`, `audio.visqol_mos`, `av_sync.lip_sync_ms.p50`,
    `video.recovery.*`) and non-scored costs (`better === "none"`, e.g. bitrate,
    CPU, peak RSS) strictly neutral (`AGENTS.md` Rule 7).
  - **Degraded-delivery inline shortfall flag (`AGENTS.md` Rule 6)**: whenever
    a cell's completeness or interruption companion crosses a degradation floor
    (e.g., frames received `< 95%`, freeze `> 10%`, audio coverage `< 95%`, or
    `audio.silence_pct > 5%`), render a compact inline shortfall badge beside
    the neutral headline value (e.g., `30% frames`, `25% frozen`, or `27%
    silent`) so an incomplete or silent capture (such as VMAF 92 over 30%
    delivered frames, or ViSQOL over 27% silence) never looks clean in an
    overview cell.
  - Maintain WCAG AA (`>= 4.5:1`) contrast across every heat step in both light
    and dark color schemes, verified mechanically in `site/test/lib.test.ts`.
- **Reusable visual clip card (`site/src/components/AvClipCard.astro`) and A/V
  Hero (`site/src/components/AvHero.astro`)**:
  - Build a clean, reusable `AvClipCard.astro` (also reused on scenario pages)
    that shows for one measured cell:
    - Stack name with protocol accent + link to the cell evidence page and
      `/compare/?a=...`.
    - Media frame showing `worst.webp` (or `poster.webp`) from
      `site/src/lib/previews.ts` with the plain-English moment badge (e.g.
      `"Longest freeze (2.1 s)"`, `"Dropped to 180p"`, `"Steady 720p"`), a
      compact toggle to view the 4-frame `strip.webp` filmstrip, and a Play
      button that swaps in `<video controls autoplay playsinline poster={poster.webp} src="...comparison.mp4">`
      on click (gracefully falling back to `<video controls preload="metadata">`
      if previews are absent).
    - 4 crisp headline stat chips: **Video delay** (`video.latency_ms.p95`,
      neutral), **Frozen** (`video.freeze_pct`, objective interruption shade),
      **Picture** (`video.vmaf.mean`, neutral with inline shortfall flag when
      delivery is degraded), and **Sound** (`audio.audio_coverage_pct`,
      objective completeness shade), with full paired context & seed spread in
      each chip's tooltip (`data-tip` / `data-lines`).
  - Add `AvHero.astro` at the top of `site/src/components/Suite.astro`:
    - Dynamically pick a flagship impaired scenario in the current suite
      (`cellular-step` or `av-bloat` for `bufferbloat`; `bw-drop` or
      `lossy-wifi` for `livetok-parity`; falling back to the first impaired
      scenario in the suite).
    - Show curated protocol leads (one representative stack per protocol
      present—e.g. Chrome WebRTC P2P, LiveKit SFU, MoQ JS Relay, MoQ Native
      Direct, plus QMux/HLS when Epoch 2 is present—with a clean link to the
      scenario's full visual gallery & comparator).
    - Rewrite the `Suite.astro` lede copy in plain, human language (removing
      the old "Orange shading marks missing frames or sound only..." prose).
- **Decluttered, scannable Matrix (`site/src/components/Matrix.astro`,
  `site/src/lib/views.ts`)**:
  - Reorder `VIEWS` so human-felt quality comes first (`Frozen picture`,
    `Video delay`, `Picture quality`, `Sound received`, `Voice quality`,
    `Lip sync`, `Time to 720p`, `Frames received`, `Audio delay`), defaulting
    to `Frozen picture`.
  - Simplify each matrix cell face to **1 crisp headline number** (shaded only
    on objective completeness/interruption views, neutral on trade-off views,
    plus a compact inline shortfall badge only when a completeness/freeze
    companion is degraded, keeping healthy cells clutter-free). Remove inline
    seed ranges, offered/delivered bitrates, and simulcast copy lines from the
    cell face while attaching the full paired readout
    (`readout(run, cell, view.key).paired`, `copies()`, seed range, IQR, and
    per-seed values) to the cell's hover/focus tooltip (`data-lines`) and
    accessible screen-reader text.
  - Add clean CSS-only segmented controls above the matrix:
    - **Direction switcher (`Sending` / `Receiving`)** so the table shows 1
      spacious column per scenario instead of 8 cramped columns (displaying
      symmetric single-run direct stacks under both directions with a subtle
      note, and keeping playback-relay `Not measured` behavior intact on
      `Sending`).
    - **Stack scope switcher (`Protocol leads` / `All stacks`)** defaulting to
      `All stacks` or `Protocol leads` cleanly so the overview never overflows
      unnecessarily while keeping every measured cell in HTML and one click
      away.
  - Fold `Notes` (`Not equal here`) under `Matrix.astro` behind `<details>`
    (`fold` prop, matching Voice), and include a small preview thumbnail from a
    lead stack in `"The networks"` cards at the bottom of `Suite.astro`.
- **Tests & documentation**:
  - Update `site/test/lib.test.ts` and `site/test/pages.test.ts` to verify:
    - Heat shading applies strictly to objective completeness/interruption
      metrics with WCAG `>= 4.5:1` contrast, while subjective trade-offs
      (latency, VMAF, ViSQOL, lip sync, recovery) and `better === "none"` costs
      stay neutral and composite "winner" labels remain banned.
    - Degraded-delivery inline flagging holds mechanically: a synthetic cell
      with high VMAF (e.g. 92) and poor frame delivery (e.g. 30% frames
      received) stays neutral and displays an inline shortfall flag on the
      `Picture quality` view, and a synthetic cell with high ViSQOL and heavy
      `audio.silence_pct` (e.g. 27% silence) displays an inline silence
      shortfall flag on `Voice quality` and `Audio delay`.
    - A/V home pages render `AvHero` images (`worst.webp` / `strip.webp`) and
      on-demand video controls for protocol leads.
    - Matrix cells display clean single headline numbers while tooltips /
      accessible attributes and cell/detail pages retain all paired metrics
      (`video.frames_received_pct`, `video.freeze_pct`, `link.bitrate_bps`,
      `link.offered_bitrate_bps`, `audio.audio_coverage_pct`,
      `audio.silence_pct`, and `copies()`).
    - Staged Epoch 2 synthetic build (`BENCH_AV_EPOCH=2`) continues to pass
      cleanly with playback-relay `Not measured` handling and `tcp-bloat`.
  - Update the A/V overview bullets in `site/README.md`.
  - Run `just check` and `just site`.

## Required

- [Generate media preview stills and audio waveforms for site builds](/quest/m5/generate-site-media-previews.md) - provides `poster.webp`, `worst.webp`, and `strip.webp` previews via `site/src/lib/previews.ts`

## Related

- [Redesign A/V scenario, cell, and comparator pages with inline video and frame galleries](/quest/m5/redesign-av-scenario-and-compare.md) - reuses `AvClipCard.astro` and `heat.ts` objective completeness cues across scenario, cell, and comparator pages
- [Redesign Voice AI pages with audio waveforms, curated overview, and simpler bars](/quest/m5/redesign-voice-pages-for-humans.md) - parallel human-first redesign for `/voice/`
