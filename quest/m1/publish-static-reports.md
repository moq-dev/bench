# [M] Generate static SVG charts, overlaid timelines, and summary reports in publish

## Goal

Add `python3 -m publish report` to emit portable zero-JS light/dark SVG charts
(paired trade-off frontiers and multi-stack overlaid dynamic timelines),
paired Markdown summary tables (`results.md`), and a compact `summary.json`
for `README.md` and `moq.dev`, served directly from `bench.moq.dev` R2 with
zero automated git commits.

## Plan

Decided 2026-12-25 (maintainer, `/quest-plan`):

- ✅ Serve generated SVGs, `summary.json`, and `results.md` from
  `bench.moq.dev` R2 under versioned run paths and `/latest/` aliases with zero
  automated git commits (rejected: auto-open a PR updating committed
  `docs/results.md` and SVGs on every monthly publish).
- ✅ Enforce `AGENTS.md` Rules 6 and 7 strictly across every generated chart
  and Markdown table: never display VMAF/ViSQOL/WER without paired coverage and
  bitrate/latency context, report seed ranges alongside medians, and never
  declare subjective winners.

Implementation steps:

1. **Build `publish/report.py` and `python3 -m publish report` CLI**:
   - Accept `<data-dir> <out-dir>` (consuming the output of `publish pull`,
     `publish preview`, or `publish synthetic`) and generate deterministic,
     reproducible artifacts per published suite (`av` and `voice`):
     - **Portable light/dark SVG trade-off frontiers** (inline CSS
       `prefers-color-scheme`, crisp viewBox, zero JS):
       - A/V per scenario/mode: `Video p95 latency vs Picture frozen %` and
         `Kernel link bitrate vs VMAF` with visible `frames_received_pct`
         annotations and a partial-outage lane for missing coordinates.
       - Voice: `WER vs End-of-Turn Latency` Pareto sweeps driven from
         `run.json`'s `groups["budget"].scenarios` (mirroring
         `site/src/components/voice/Pareto.astro` and `publish/voice.py:groups()`,
         never filtering by `pareto-*` scenario names, so all 10 contenders—the
         6 `UNBUDGETED` WebRTC/WebSocket rows on the matching `blackout-*`
         scenarios plus MoQ's default 750 ms point and swept budgets—plot
         together), and `tts-blackout-2000` reply speech coverage vs TTFA.
         Show dropped endings in a separate lane at their observed WER.
       - Mirror `site/src/lib/tradeoff.ts` on both suites. Plot each seed's
         paired coordinates, highlighting the seed nearest the two medians
         by range-normalized L1 distance, breaking ties by seed number.
     - **Multi-stack overlaid dynamic timeline SVGs**: for dynamic A/V profiles
       (`cellular-step`, `cellular-deep`, `av-bloat`, `bw-drop`, `game-stream`,
       `screen-share`), read each stack's median-seed `timeline.jsonl` (when
       available beside `run.json`) and plot all stacks' video delay and
       resolution/freeze bands on one shared time axis beneath the link
       capacity curve.
     - **`results.md`**: paired Markdown summary tables per suite with pinned
       component versions, host hardware, and links to playable `comparison.mp4`
       or `conversation.wav` evidence on `bench.moq.dev`.
     - **`summary.json`** (<20 KB): compact headline metrics, component pins,
       and chart SVG URLs for direct consumption by `moq.dev`.

2. **Publish and serve report artifacts from R2**:
   - Upload generated artifacts inside `publish/__main__.py` (`publish upload`)
     under immutable `runs/<epoch>/<run_id>/charts/*.svg`,
     `runs/<epoch>/<run_id>/summary.json`, and
     `runs/<epoch>/<run_id>/results.md` (included in `files.json`), and update
     latest convenience pointers (`latest/summary.json`, `latest/results.md`,
     `latest/charts/*.svg`, and `voice-latest/...`) atomically after
     `latest.json` / `voice-latest.json`.
   - Extend `site/worker/index.ts` `KEY` allowlist to serve `.svg` and `.md`
     with appropriate `Content-Type` and `Access-Control-Allow-Origin: *` under
     `runs/`, `latest/`, and `voice-latest/`.
   - Update `site/src/pages/llms.txt.ts` and `README.md` to reference the live
     `bench.moq.dev/latest/summary.json`, `results.md`, and chart URLs.

3. **Verify**:
   - Add unit tests in `publish/test_publish.py` (generating reports from
     synthetic A/V and Voice runs, verifying valid XML/SVG, paired metrics,
     <20 KB `summary.json`, and deterministic output) and `site/test/worker.test.ts`
     (verifying `.svg`/`.md` R2 key routing and CORS headers).
   - Run `just check` and `just ci`.

## Related

- [Publish the first A/V run and launch bench.moq.dev](/quest/m1/site-and-schedule.md) - produces the first live artifacts once published
- [Add interactive side-by-side comparator, Methodology Cards, and cell repro receipts](/quest/m1/side-by-side-comparator-and-cards.md) - complementary interactive views on `bench.moq.dev`
- [Mirror reverse-path impairment, drop uncongested Voice cellular profiles, and count A/V offered bytes](/quest/m0/bias-reverse-netem-and-voice-profiles.md) - adds kernel-counted offered wire bitrate beside delivered wire bitrate on A/V reports
- [Annotate trends with component versions and emit run-over-run regression diffs](/quest/m1/version-trends-and-regression-diff.md) - complementary run-over-run diff reporting
