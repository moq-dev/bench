# [M] Generate media preview stills and audio waveforms for site builds

## Goal

Generate deterministic, lightweight visual and audio preview assets for the
latest A/V and Voice runs—working identically for already-published immutable
R2 runs (inside the secret-free `bench.yml` `build` job via public
`https://bench.moq.dev/runs/...`), local diagnostic previews (`publish preview`),
and synthetic builds (`publish synthetic`)—without mutating locked `runs/`
objects in R2, touching `publish pull`, changing `run.json` schemas, or
decoding untrusted media inside any job that holds secrets.

Boundaries:

- Do not alter immutable `runs/` R2 artifacts, `files.json`, `run.json`, or
  `site/worker/index.ts`.
- Do not modify `publish pull` or `publish/ci/upload` (preserving the
  `site/test/workflow.test.ts` release-compatibility contract, avoiding any
  `release/bench` cutover, and keeping `ffmpeg` / media decoding completely out
  of the `upload` job that holds `R2_SECRET_ACCESS_KEY` and `BUNDLE_KEY`).
- Keep UI layout changes out of this quest; deliver the `publish/previews.py`
  generator, secret-free `build`/local asset plumbing, typed
  `site/src/lib/previews.ts` loader, and verification tests so downstream site
  quests can render images, video posters, filmstrips, and audio waveforms
  immediately.

## Plan

Decided 2026-12-31 (maintainer, `/quest-plan` from live `bench.moq.dev` audit;
refined after round-1 review):

- ✅ Derive visual stills (`.webp`) and Voice stereo waveform peak envelopes
  during the secret-free site `build` stage (`python3 -m publish previews`)
  from public immutable `https://bench.moq.dev/runs/...` evidence (or local
  `$BENCH_DATA` bundles for `preview`/`synthetic`), so already-published R2
  runs gain images, video posters, and waveforms on the next `deploy` and on
  every scheduled run without re-measuring, without changing `publish pull`,
  and without decoding untrusted MP4s in the secret-holding `upload` job
  (rejected: running `ffmpeg` inside `publish/ci/upload pull`; waiting for
  future measured sweeps only; keeping media off overview pages).
- ✅ Key `previews/manifest.json` strictly by seed (`cells[path].seeds[seed]`
  plus `representative_seed`) and generate Voice waveforms for every seed of
  the latest Voice run, making cross-seed misattribution structurally
  unrepresentable.

Implementation steps:

- **Preview generator (`publish/previews.py`)**:
  - **Representative seed selection (exact parity with site & static reports)**:
    - A/V: for each `status == "ok"` cell in the latest A/V run, pick the
      middle seed ordered by
      `(video.latency_ms.p95 is None, latency_ms.p95 or 0, int(seed))`
      (matching `publish/report.py:timeline()`).
    - Voice: for each `status == "ok"` cell in the latest Voice run, pick
      `representative_seed` using the exact same `price()` + `middle()` rules
      as `site/src/lib/voice/run.ts`:
      - `aec`: `["aec.double_talk_wer", "aec.speech_coverage_pct"]`,
      - `direction == "up"`: `["uplink.wer", "uplink.end_of_turn_ms"]`,
      - `direction == "down"`: `["downlink.speech_coverage_pct", late]` where
        `late` is `"downlink.ttfa_ms"` when `placement == "start"`, else
        `"downlink.added_delay_ms"` when present in `run.metrics`, else
        `"downlink.latency_ms.p95"` (Epoch 3).
      - Null values sort last; tie-break by numeric seed ascending.
  - **A/V image extraction (`ffmpeg` `libwebp` quality ~80, from `comparison.mp4` + `timeline.jsonl`)**:
    - Extract for each cell's `representative_seed` and store under
      `cells[cell_path].seeds[str(seed)]` (alongside `representative_seed`):
      - Compute deterministic timestamps inside the scored window
        `[warmup_s, video_end_s]` clamped safely within the actual MP4
        duration:
        - `poster.webp` (960×270 side-by-side Source | Received): first steady
          720p scored frame (`fresh`, `height >= 720`, `freeze_ms == 0`),
          falling back to scored midpoint.
        - `worst.webp` (960×270 side-by-side Source | Received): most telling
          degraded scored moment in strict priority order:
          1. midpoint of the longest scored freeze (`>= 150 ms`) -> reason
             `"Longest freeze (<dur>)"`,
          2. first scored frame at the lowest observed resolution `< 720p` ->
             reason `"Dropped to <H>p"`,
          3. scored frame with peak `latency_ms` (`> 150 ms`) -> reason
             `"Peak delay (<dur>)"`,
          4. scored midpoint -> reason `"Steady <H>p"`.
        - `strip.webp` (1280×180 horizontal 4-frame filmstrip of the Received
          right half only: `crop=640:360:640:0,scale=320:180`, 4 frames stacked
          horizontally): aligned across capacity-step phases when link `steps`
          exist, else at 15%, 40%, 65%, and 90% of scored duration.
      - Record `{ poster, worst, worst_at_s, worst_reason, strip, strip_at_s }`
        under `av.cells[cell_path].seeds[str(seed)]` in
        `$BENCH_DATA/previews/manifest.json`.
  - **Voice waveform extraction (pure Python `wave` + `numpy`, all seeds)**:
    - For **every seed** of every `status == "ok"` cell in the latest Voice
      run, read `conversation.wav` (uplink & `aec`) and `reply.wav` (downlink
      & `aec`).
    - Compute `120` fixed time buckets of peak amplitude per channel (left =
      source/caller or synth, right = received/agent or caller), normalized
      jointly across both channels of the clip to integers `0..100` so silence,
      blackout gaps, level differences, and leaked echo are visually accurate.
    - Record `{ duration_s, bins: 120, up?: { left, right }, down?: { left, right } }`
      under `voice.cells[cell_path].seeds[str(seed)]` (alongside
      `representative_seed`) in `$BENCH_DATA/previews/manifest.json` (~360 KB
      JSON total across all 3 seeds, zero extra binary files per Voice cell).
  - **Fast content-hash caching & secret-free public HTTPS fetch**:
    - Cache extracted WebPs and waveforms by input content hash (plus timestamp
      tuple for A/V) so `publish synthetic` reuses shared synthetic clips/WAVs
      and completes in ~1–2 seconds.
    - Expose `python3 -m publish previews <data-dir> [--origin URL]` in
      `publish/__main__.py`:
      - When the latest run's evidence files exist locally under `<data-dir>`
        (`synthetic`, `preview`), read them directly from disk.
      - When `--origin` is passed (e.g. `https://bench.moq.dev` in the
        secret-free `build` job), fetch only the newest run's immutable
        `<origin>/runs/...` evidence files using an explicit `User-Agent`
        header (`moq-bench-site-build/1.0`)—restricting `--origin` to
        `https://` (or `http://127.0.0.1` / `http://localhost` for tests)—into
        per-worker `tempfile.TemporaryDirectory()` files inside a bounded
        `ThreadPoolExecutor`, extract previews, and delete each raw MP4/WAV
        immediately.
      - Never touch `publish pull` or `publish/ci/upload`.
- **Local build, CI `build` job, and typed site loader**:
  - Call `previews.generate(...)` from `publish synthetic` and `publish preview`
    (so local data directories always carry previews automatically), and invoke
    `python3 -m publish previews "$RUNNER_TEMP/data" --origin https://bench.moq.dev`
    inside the secret-free `build` job of `.github/workflows/bench.yml` right
    before `bun run --cwd site build`.
  - Copy `$BENCH_DATA/previews/` into `site/dist/previews/` as regular files
    (never symlinks, preserving `bench.yml`'s `Refuse links in the built site`
    gate) in `justfile` (`site` recipe), `site/test/fixture.ts` (and
    `site/test/run`), and `.github/workflows/bench.yml` (`build` job).
  - Add typed `site/src/lib/previews.ts` reading
    `$BENCH_DATA/previews/manifest.json`:
    - Expose per-seed lookup helpers (`avPreview(run, path, seed)`,
      `voicePreview(run, path, seed)`) that return `null` whenever the
      requested seed is absent from `cells[path].seeds`—so downstream
      components cannot accidentally display another seed's still or waveform.
    - Validate format version and fail closed if any manifest-referenced
      `.webp` file is missing from `$BENCH_DATA/previews/` (or if
      `BENCH_PREVIEWS_REQUIRED=1` and the manifest is missing).
    - Return `null` cleanly when no manifest exists in ad-hoc unit tests.
  - Document `python3 -m publish previews` and the static `previews/` output in
    `publish/README.md`.
- **Tests & validation**:
  - Add `publish/test_previews.py` covering deterministic timestamp picking
    (freeze, downscale, peak-delay, and clean timelines), WebP dimensions
    (`960×270` and `1280×180`), Voice stereo waveform channel separation & gap
    detection for all seeds, `representative_seed` parity across Voice Epoch 3
    (`downlink.latency_ms.p95`) and Epoch 4 (`downlink.ttfa_ms` on `start`,
    `downlink.added_delay_ms` on `mid`), content-hash deduplication, and
    `--origin` HTTP fetching against a local test server (including rejecting
    non-HTTPS remote origins).
  - Add `site/test/lib.test.ts` and `site/test/voice.test.ts` tests for
    `site/src/lib/previews.ts` (valid manifest load, per-seed lookup returning
    `null` on unpreviewed seeds, missing referenced image fail-closed error,
    absent-manifest fallback, and exact parity between manifest
    `representative_seed` and `Play` / `middle()` seed selection).
  - Verify `site/test/workflow.test.ts` passes unchanged (`upload` remains
    untouched; `build` holds zero secrets).
  - Update `quest.toml` `[tests.publish]` and `[tests.site]` paths/commands if
    needed so `test_cache.py` passes cleanly.
  - Run `just check` and `just site`.

## Required

- [Verify and cut over to Voice Epoch 4](/quest/m3/verify-voice-epoch-4.md) - freezes `publish/`, `quest.toml`, and `.github/workflows/bench.yml` until the rehearsed Epoch 4 cutover completes

## Related

- [Redesign A/V home page with visual hero, human scorecard, and objective completeness cues](/quest/m5/redesign-av-home-for-humans.md) - consumes A/V posters, worst-moment stills, and filmstrips on `/` and suite pages
- [Redesign A/V scenario, cell, and comparator pages with inline video and frame galleries](/quest/m5/redesign-av-scenario-and-compare.md) - consumes A/V posters, worst-moment stills, and filmstrips across scenario, cell, and comparator pages
- [Redesign Voice AI pages with audio waveforms, curated overview, and simpler bars](/quest/m5/redesign-voice-pages-for-humans.md) - consumes per-seed Voice stereo waveform envelopes on `/voice/` and Voice detail pages
