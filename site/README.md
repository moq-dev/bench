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

- `src/lib/data.ts` alone reads `run.json`. A new epoch or schema version stops the build until `KNOWN` lists it, so
  check what changed first.
- `src/lib/readout.ts` alone turns a metric into text, and returns the metrics it must be shown with. VMAF and ViSQOL
  never appear without coverage and freezes or silence.
- `src/lib/trend.ts` breaks lines where the epoch or schema version changes.
- Stacks are listed alphabetically and share one color. Heat shows distance from perfect.
- Missing, void and failed cells say so.
- Before the first published run, `src/empty/` is the whole site, and it says that there are no results.

A new suite in `run.json` gets its own tab. Another kind of benchmark, such as Voice, adds its reader beside `data.ts` and
a tab in `src/layouts/Page.astro`, and its publisher writes `<kind>-latest.json` beside `latest.json`.
