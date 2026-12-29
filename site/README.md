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

Use `python3 -m publish preview` instead of `synthetic` to inspect local diagnostic captures. Public builds (`BENCH_PUBLIC=1`) refuse unpublished data. To rehearse a staged Voice epoch, pass `--epoch <n>` to `publish` and set `BENCH_VOICE_EPOCH=<n>` for the site build. Neither shows a staged epoch as published.

## Design invariants

- **Suite visibility:** a suite appears once it has a run (`/` for Video calls, `/voice/` for Voice AI). The first suite with a run is also the home page; before any run, the home page states there are no results. A page's `getStaticPaths` omits it while its suite has no run.
- **Trends:** a suite's Trends link appears from its second run; the route exists from the first. `src/lib/trend.ts` breaks lines whenever the epoch or schema version changes.
- **Data boundary:** `src/lib/data.ts` alone reads `run.json`. Any unknown epoch or schema version stops the build until `KNOWN` (A/V) or `profiles/voice/epochs.toml` (Voice) adds it. Voice tables come from `run.json`, or from `profiles/voice/schema.toml` for a run published before it carried them.
- **Paired readouts:** `src/lib/readout.ts` alone formats metrics and always returns their required catalog companions (e.g., VMAF with coverage, freezes, and bitrate; ViSQOL with coverage and silence; WER with speech coverage, turn delay, and trailing loss).
- **Voice arrival vs. playout bars:** from Voice epoch 3, each caller test's bar shows a solid segment ending when the last speech arrived (`speech_arrived_ms`) and a lighter extension for real-time playout (`end_of_turn_ms`). Narrow screens print the whole delay; tapping reveals both numbers.
- **Neutral ordering and shading:** `rows()` in `src/lib/views.ts` groups stacks by protocol, then direct vs. server, then alphabetically. `data-protocol` assigns protocol colors without ranking. Heat shading marks only objective delivery completeness (missing frames or sound); trade-off metrics remain neutral with no declared winner.
- **Voice latency sweeps & audio playback:** `tests()` in `src/lib/voice/run.ts` groups scenarios that differ only in `max_latency_ms` so budgeted stacks show every limit in one lane. Every measured Voice row includes a play button for what the listener received; multi-seed rows play the middle seed chosen by `middle()` (sorted by loss/error then delay, or double-talk WER then speech coverage for `aec`).
- **Evidence scrubber:** `src/scripts/scrubber.ts` synchronizes each cell chart and player. The side-by-side comparator is a separate two-track companion owning two media clocks on one shared timeline.
- **Honest gaps and caveats:** missing, void, and failed cells say so explicitly. Comparability notes from `publish/catalog.json` (A/V) and `publish/voice.json` (Voice) render beside the numbers they affect; Voice tests with unequal conditions also state that in their intro.
- **Data-driven layout:** new network groups in `run.json` automatically get their own tab, and Voice test groups appear once the epoch defines scenarios for them.
