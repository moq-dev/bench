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
- From Voice epoch 3, a caller test's bar has a solid part that ends when the last speech arrived, and a light part for
  an agent that listens no faster than people talk. Phones print only the whole delay, so the tap leads to both numbers.
- `src/lib/trend.ts` breaks lines where the epoch or schema version changes.
- Stacks are grouped by protocol, then by whether a server sits between, and listed alphabetically within each.
  `rows()` in `src/lib/views.ts` sets that order, and `data-protocol` gives each protocol one color that says nothing
  about how well it did. Heat shading marks only missing frames or sound. Latency, freezes, VMAF, ViSQOL, lip sync and
  startup are neutral numbers beside the metrics they trade against, with no declared winner.
- A Voice stack with a max latency shows every limit it ran, as thin bars in one lane. `tests()` in
  `src/lib/voice/run.ts` joins the scenarios that differ only in that limit.
- Every measured Voice row has a play button for what its listener received: the agent, or the caller where the test
  drops the reply. A row that sums up several seeds plays the middle one, which `middle()` picks by words lost and then
  by delay, so nobody picks a clip by ear.
- Missing, void and failed cells say so.
- What is not equal between rows is printed beside the numbers it touches, from `publish/catalog.json` (A/V) and
  `publish/voice.json` (Voice). The Voice results page folds the list under each test, so a test whose rows do not face
  the same conditions has to say that in its intro.

The data decides what shows. A new group of networks in `run.json` gets its own tab, and a Voice question gets its section
once the epoch has a test for it.
