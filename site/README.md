# bench.moq.dev

A static Astro site built from [published runs](../publish/README.md), plus a Cloudflare Worker (`worker/index.ts`) that serves run JSON, static reports, and media evidence from R2 with byte-range support.

## Local development

Build once with synthetic data using `nix develop --command just site`, or use the lighter `.#publish` shell to run the build, local Worker preview, and test suite step by step:

```bash
nix develop .#publish --command site/scripts/install
nix develop .#publish --command python3 -m publish synthetic .tmp/data
cd site && export BENCH_DATA=$PWD/../.tmp/data
nix develop ..#publish --command bun run build
nix develop ..#publish --command bun scripts/serve.ts   # http://127.0.0.1:8787, with evidence
nix develop ..#publish --command test/run               # build, lint, type-check, and tests (PR + gate tier)
```

The installer links `site/node_modules` to a shared copy under `$BENCH_CACHE_DIR/site-modules` (by default `~/.cache/moq-bench/site-modules`). Run it again after changing the lockfile. To edit dependencies locally, unlink the symlink first and run `bun install` in `site`. The installer keeps real directories local.

`synthetic` and `preview` write every recording. `pull` leaves them in the bucket, so run `bun run evidence` after it to fetch the few that the pages draw. A build without one stops.

Use `python3 -m publish preview` instead of `synthetic` to inspect local diagnostic captures. Public builds (`BENCH_PUBLIC=1`) refuse unpublished data. Voice Epoch 4 is active and none is staged. Published Epochs 1 and 3 load without an override. To preview a future staged Voice epoch, pass `--epoch <n>` to `publish` and set `BENCH_VOICE_EPOCH=<n>` for the site build. A staged epoch cannot appear as published.

## Design invariants

- **Pages:** `/` only links to `/video/` and `/voice/`. Each of those opens on one network or test as every stack played it, then shows all of them as a grid of faces. The numbers, clips and raw files are one click further, on the scenario and cell pages. A suite has no link and no pages until it has a run, and before any run `/` says that there are no results.
- **Few words, drawn by hand:** the style is moq.dev's: dark only, its drawings in `src/drawn/`, and lines from `src/lib/pen.ts` that wobble the same way in every build. Keep taglines, film stills and explanations off these pages. A color means a protocol in the charts and missing media in the faces. The two sets share no color, so no protocol looks graded.
- **Drawn from evidence:** `src/lib/video.ts` and `src/lib/voice/chart.ts` name the recordings behind each chart, `scripts/evidence.ts` fetches exactly those, and `src/lib/evidence.ts` refuses to draw without them. Each line is the cell's middle seed, and the numbers beside it are that call's own. The grid under it has the medians. A Video row plays its call's `comparison.mp4` under the line (`src/scripts/preview.ts`), and shows no picture until then. A test holds the frozen part of a line to the grader's own arithmetic.
- **Only missing media is judged:** `src/lib/severity.ts` gives a face or a color to missing frames, sound and speech, freezes, silence, and numbers that could not be measured, and to nothing else. It never looks better than the worst thing missing with it, and one lost call in a cell counts as broken even where the median hides it. Delay, sharpness and wrong words have no threshold here: a mark as big as the number draws them in one neutral color, with what is missing printed beside it. In the echo test, hearing everything earns no happy face, because the echo is heard too.
- **Interaction without scripts:** the networks, tests, views and MoQ max latencies are radio buttons that `:has()` follows, so every choice is in the HTML. Scripts only add tooltips and playback.
- **Trends:** a suite's Trends link appears from its second run; the route exists from the first. `src/lib/trend.ts` breaks lines whenever the epoch or schema version changes.
- **Data boundary:** `src/lib/data.ts` alone reads `run.json`. Any unknown epoch or schema version stops the build until `KNOWN` (A/V) or `profiles/voice/epochs.toml` (Voice) adds it. Voice tables come from `run.json`, or from `profiles/voice/schema.toml` for a run published before it carried them.
- **Paired readouts:** `src/lib/readout.ts` alone formats metrics and always returns their required catalog companions (e.g., VMAF with coverage, freezes, and bitrate; ViSQOL with coverage and silence; WER with speech coverage, turn delay, and trailing loss).
- **Voice arrival vs. playout bars:** from Voice epoch 3, each caller test's bar shows a solid segment ending when the last speech arrived (`speech_arrived_ms`) and a lighter extension for real-time playout (`end_of_turn_ms`). Narrow screens print the whole delay; tapping reveals both numbers.
- **Neutral ordering:** `rows()` in `src/lib/views.ts` groups stacks by protocol, then direct vs. server, then alphabetically. Nothing is sorted by result, and no winner is declared. `nick()` is the short name beside a protocol.
- **Voice latency sweeps & audio playback:** `tests()` in `src/lib/voice/run.ts` groups scenarios that differ only in `max_latency_ms` so a stack with a max latency never shows at only one of them without saying which. Every measured Voice row includes a play button for what the listener received; multi-seed rows play the middle seed chosen by `middle()` (sorted by loss/error then delay, or double-talk WER then speech coverage for `aec`).
- **Evidence scrubber:** `src/scripts/scrubber.ts` synchronizes each cell chart and player. The side-by-side comparator is a separate two-track companion owning two media clocks on one shared timeline.
- **Honest gaps and caveats:** missing, void, and failed cells say so explicitly. Comparability notes from `publish/catalog.json` (A/V) and `publish/voice.json` (Voice) render beside the numbers they affect; Voice tests with unequal conditions also state that in their intro.
- **Data-driven layout:** new networks and Voice tests in `run.json` join the charts and the grid by themselves.
