# [M] Drive reports, synthetic bundles, and site trade-off charts from one catalog and shared plot primitives

## Goal

Collapse duplicated metric/table registries, synthetic bundle scaffolding,
schema-backfill loops, and SVG trade-off chart generators across `publish/` and
`site/` so adding a metric, scenario, or adapter updates one catalog definition
and flows automatically through `publish/report.py`, synthetic runs, and
`bench.moq.dev` — without breaking retained epoch-1 `run.json` compatibility or
weakening `AGENTS.md` Rules 6–7 (coverage pairing and neutral trade-offs).

## Plan

Verified reporting, publishing, and site duplication on `main`:

- **Stale hardcoded metric columns and unit scales in `publish/report.py`**:
  `publish/report.py` hardcodes `COLUMNS["av"]`, `COLUMNS["voice"]`,
  `DELIVERY`, `QUALITY`, `CALLER`, `ANSWER`, and `SCALE` (`RATE: .001`,
  `CODEC: .001`, `WER: 100`) instead of reading metric labels and unit scaling
  from `data["metrics"]` (`publish/catalog.json` and `publish/voice.json`). As
  a result, `publish/report.py` has already drifted behind schema-11 A/V
  (`cadence_jitter_ms`, `unreadable_frames`, `lip_sync_ms.*`, `dnsmos_*`,
  `resources.*`) and schema-16 Voice (`entity_accuracy_pct`, `aec.*`,
  `downlink.latency_ms.*`, `resources.*`).
- **Duplicated suite descriptor & synthetic bundle loops in `publish/`**:
  `publish/run.py` and `publish/voice.py` expose an informal duck-typed suite
  interface to `publish/__main__.py` and `publish/report.py`, while
  `publish/synthetic.py` and `publish/synthetic_voice.py` duplicate the
  hardlink-deduplicated bundle writer (`bundle()`) and the multi-run
  gap-injection driver (`site()`).
- **Duplicated metric tables, schema backfills, and SVG scatter plots in `site/`**:
  - `site/src/lib/views.ts` (`TABLES`, `tablesFor()`, `avNotes()`) and
    `site/src/lib/voice/run.ts` (`TABLES`, `tables()`, `notes()`) re-declare
    every metric key already listed in `publish/catalog.json` and
    `publish/voice.json` and duplicate table/note filtering.
  - `site/src/lib/data.ts` duplicates full run-rewriting loops in
    `avSchema10()` and `voiceSchema15()` to inject unavailable legacy metrics
    into retained runs.
  - `site/src/components/AvTradeoff.astro` and
    `site/src/components/voice/Pareto.astro` duplicate `tidy()` (copied
    verbatim between `AvTradeoff.astro` and `site/src/lib/voice/run.ts`), SVG
    axes/grids/ticks, seed/medoid dot groups, outage/dropped-ending lanes, and
    collision-avoiding leader labels.

Implementation steps:

1. **Make `publish/report.py` catalog-driven**:
   - Derive column labels and unit formatting/scaling (`bps -> kb/s`,
     `ratio -> %`, etc.) from `data["metrics"]` instead of hardcoded `SCALE`
     and display-label dictionaries in `publish/report.py`.
   - Move report headline column lists and chart axis specs into declarative
     entries in `publish/catalog.json` and `publish/voice.json` (falling back
     gracefully when rendering retained historical `run.json` files that lack
     the new optional keys), keeping `summary.json` under its 20 KB cap and
     preserving existing `charts/*.svg` and `results.md` conventions.

2. **Extract shared suite and synthetic bundle helpers in `publish/`**:
   - Define an explicit `Suite` protocol/dataclass in `publish/suite.py`
     consumed by `publish/__main__.py`, `publish/report.py`, `publish/run.py`,
     and `publish/voice.py`, unifying common link formatting and run-header
     assembly.
   - Extract a shared hardlink-deduplicated `BundleWriter` and shared
     `build_synthetic_site()` helper used by both `publish/synthetic.py` and
     `publish/synthetic_voice.py`, removing the duplicated `bundle()` file
     caching and `site()` gap-injection loops.

3. **Unify metric tables, schema backfills, and SVG scatter primitives in `site/`**:
   - Replace `avSchema10()` and `voiceSchema15()` in `site/src/lib/data.ts`
     with one declarative `BACKFILLS` table + `backfillRun()` helper so future
     retained-schema adapters are single data entries.
   - Reorder `publish/voice.json`'s `uplink` metrics so `uplink.end_of_turn_ms`
     and `uplink.trailing_lost_ms` lead the section (preserving the
     lateness-first display rule), then derive `TABLES` in
     `site/src/lib/views.ts` and `site/src/lib/voice/run.ts` from section
     prefix order over `run.metrics` (with a stable fallback order for retained
     runs) and unify `tablesFor()`/`tables()` and `avNotes()`/`notes()`.
   - Move `tidy()` into `site/src/lib/tradeoff.ts` (deleting the duplicate in
     `AvTradeoff.astro`) and extract shared SVG scatter-panel layout and
     rendering (`site/src/components/ScatterPanel.astro` + `tradeoff.ts` axis,
     tick, outage-lane, medoid/seed, and leader-label helpers) shared by
     `AvTradeoff.astro` and `voice/Pareto.astro` while preserving all neutral
     paired-metric disclosures and accessibility labels (`AGENTS.md` Rule 7).

4. **Verify**:
   - Add tests in `publish/test_publish.py` and `site/test/` verifying:
     - `publish/report.py` reads labels and unit scales from `data["metrics"]`
       and keeps `summary.json` under 20 KB across both suites,
     - retained schema-10 A/V and schema-15 Voice runs still parse and render
       cleanly via `backfillRun()`,
     - adding a new metric to `catalog.json` / `voice.json` surfaces
       automatically in derived site tables without editing a second hardcoded
       key list,
     - `AvTradeoff.astro` and `voice/Pareto.astro` render identical accessible
       seed dots, medoids, outage/dropped-ending lanes, and tooltips through
       the shared scatter component.
   - Run `just check` and `just ci`.

## Waiting

- Maintainer: should `publish/report.py` expand `results.md` to include all section-grouped metrics present in `run.json["metrics"]` while keeping `summary.json` compact via `report.headline_columns`, or keep both `results.md` and `summary.json` on the same compact column list?
  - Keep `summary.json` compact via declarative `report.headline_columns` in `catalog.json`/`voice.json` and include full section-grouped metrics in `results.md` (Recommended) - stays well within the 20 KB `summary.json` cap while ensuring `results.md` never silently drops newly added schema metrics.
  - Keep both `summary.json` and `results.md` on the same compact declarative column list - keeps `results.md` Markdown tables narrow and scannable while still eliminating hardcoded labels and unit scales from `publish/report.py`.

## Related

- [Publish full host, toolchain, corpus provenance and chart statistics](/quest/m1/peer-review-provenance-and-chart-credibility.md) - also updates `publish/report.py` SVG footers, `summary.json`, and `site/` charts
- [Add interactive side-by-side comparator, Methodology Cards, and cell repro receipts](/quest/m1/side-by-side-comparator-and-cards.md) - adds new `site/src/lib/` views over `run.json`
- [Add p99 latency, post-step recovery metrics, and A/V link-rate series](/quest/m0/p99-recovery-and-link-series.md) - adds dynamic-only A/V metrics that catalog-driven tables should respect automatically
- [Mirror reverse-path impairment, drop uncongested Voice cellular profiles, and count A/V offered bytes](/quest/m0/bias-reverse-netem-and-voice-profiles.md) - adds `link.offered_bitrate_bps` to `catalog.json` and `AvTradeoff.astro`
