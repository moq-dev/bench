# bench.moq.dev

A static Astro site built from [published runs](../publish/README.md), and a small Worker that serves their evidence from R2.

```bash
nix develop --command bun install --cwd site --frozen-lockfile
nix develop --command python3 -m publish synthetic .tmp/data
cd site && export BENCH_DATA=$PWD/../.tmp/data
nix develop .. --command bun run build
nix develop .. --command bun scripts/serve.ts    # http://127.0.0.1:8787, with the evidence
nix develop .. --command test/run                # what the gate runs
```

Use `python3 -m publish preview` instead of `synthetic` to look at your own captures. Never host that output.

Rules the code holds you to:

- A suite is on the site once it has a run. Video calls are at `/` and Voice at `/voice/`. The first suite
  with a run is also the home page, and before any run the home page says that there are no results. A page's
  `getStaticPaths` leaves it out while its suite has no run.
- A suite's Trends link shows from its second run. The page is there from the first.
- `src/scripts/scrubber.ts` keeps each cell chart and player in step. The side-by-side comparator is a separate two-track companion because it owns two media clocks and one shared timeline.
- `src/lib/data.ts` alone reads `run.json`. A new epoch or schema version stops the build until `KNOWN` lists it, so
  check what changed first.
- `src/lib/readout.ts` alone turns a metric into text, and returns the metrics it must be shown with. VMAF and ViSQOL
  never appear without coverage and freezes or silence, VMAF never without the bitrate it cost, and words wrong never
  without how late the turn ended.
- `src/lib/trend.ts` breaks lines where the epoch or schema version changes.
- Stacks are listed alphabetically and share one color. Heat shading applies strictly to objective delivery
  completeness (missing frames or sound); subjective trade-offs (latency, freezes, VMAF, ViSQOL, lip sync, startup)
  render neutrally beside paired metrics and scatter plots without declaring a winner.
- Missing, void and failed cells say so.
- What is not equal between rows is printed beside the numbers it touches, from `publish/catalog.json` (A/V) and
  `publish/voice.json` (Voice).

The data decides what shows. A new group of networks in `run.json` gets its own tab, and a Voice question gets its section
once the epoch has a test for it.
