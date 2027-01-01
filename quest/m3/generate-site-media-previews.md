# [M] Generate media preview stills and audio waveforms for site builds

## Goal

Generate deterministic, lightweight visual and audio preview assets for every
measured cell's representative seed in the latest A/V and Voice runs—working
identically for already-published immutable R2 runs (`publish pull` /
`bench.yml` `deploy`), local diagnostic previews (`publish preview`), and
synthetic builds (`publish synthetic`)—without mutating locked `runs/` objects
in R2 or changing `run.json` schemas.

Boundaries:

- Do not alter immutable `runs/` R2 artifacts, `files.json`, `run.json`, or
  `site/worker/index.ts`.
- Do not change `publish/ci/upload` stage names or inputs (preserving the
  `site/test/workflow.test.ts` release-compatibility contract).
- Keep UI layout changes out of this quest; deliver the `publish/previews.py`
  generator, build/CI asset plumbing, typed `site/src/lib/previews.ts` loader,
  and verification tests so downstream site quests can render images, video
  posters, filmstrips, and audio waveforms immediately.

## Plan

Decided 2026-12-31 (maintainer, `/quest-plan` from live `bench.moq.dev` audit):

- ✅ Derive visual stills (`.webp`) and Voice stereo waveform peak envelopes
  during `publish` / site build so already-published immutable R2 runs gain
  images, video posters, and waveforms on the next `deploy` without waiting for
  a new full measurement sweep (rejected: waiting for future measured sweeps
  only; keeping media off overview pages).
- ✅ Keep previews in `$BENCH_DATA/previews/` copied into static
  `site/dist/previews/` (regular files only, zero symlinks) rather than
  mutating locked `runs/` objects in R2 or adding Worker routes.

Implementation steps:

- **Preview generator (`publish/previews.py`)**:
  - **Representative seed selection (matching site & static report logic)**:
    - A/V: for each `status == "ok"` cell in the latest A/V run, pick the
      middle seed ordered by `(video.latency_ms.p95 is None, latency_ms.p95 or 0, int(seed))`
      (matching `publish/report.py:timeline()`).
    - Voice: for each `status == "ok"` cell in the latest Voice run, pick the
      middle seed matching `site/src/lib/voice/run.ts:middle()`
      (`["uplink.wer", "uplink.end_of_turn_ms"]` for uplink,
      `["downlink.speech_coverage_pct", "downlink.added_delay_ms", "downlink.ttfa_ms"]`
      for downlink, `["aec.double_talk_wer", "aec.speech_coverage_pct"]` for
      `aec`; null sorts last; tie-break by numeric seed ascending).
  - **A/V image extraction (`ffmpeg` `libwebp` quality ~80, from `comparison.mp4` + `timeline.jsonl`)**:
    - Compute deterministic timestamps inside the scored window
      `[warmup_s, video_end_s]` clamped safely within the actual MP4 duration:
      - `poster.webp` (960×270 side-by-side Source | Received): first steady
        720p scored frame (`fresh`, `height >= 720`, `freeze_ms == 0`), falling
        back to scored midpoint.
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
    - Record `{ seed, poster, worst, worst_at_s, worst_reason, strip, strip_at_s }`
      per cell in `$BENCH_DATA/previews/manifest.json`.
  - **Voice waveform extraction (pure Python `wave` + `numpy`)**:
    - Read `conversation.wav` (uplink & `aec`) and `reply.wav` (downlink &
      `aec`) for each cell's middle seed.
    - Compute `120` fixed time buckets of peak amplitude per channel (left =
      source/caller or synth, right = received/agent or caller), normalized
      jointly across both channels of the clip to integers `0..100` so silence,
      blackout gaps, level differences, and leaked echo are visually accurate.
    - Record `{ seed, duration_s, bins: 120, up?: { left, right }, down?: { left, right } }`
      inside `$BENCH_DATA/previews/manifest.json` (zero extra binary files per
      Voice cell).
  - **Fast content-hash caching & safe R2 streaming**:
    - Cache extracted WebPs and waveforms by input content hash (plus timestamp
      tuple for A/V) so `publish synthetic` reuses shared synthetic clips/WAVs
      and completes in ~1–2 seconds.
    - During `publish pull`, only process the newest run of each suite (older
      runs feed Trends only). Download each required file via `boto3` into a
      per-worker `tempfile.TemporaryDirectory()` inside a bounded
      `ThreadPoolExecutor`, extract previews locally with `ffmpeg`/Python, and
      delete each raw MP4/WAV immediately—never passing credentials or signed
      URLs to subprocesses.
- **Pipeline, local build, and CI wiring**:
  - Call `previews.generate(...)` from `publish/__main__.py` in `pull`,
    `preview`, and `synthetic` (writing `$BENCH_DATA/previews/manifest.json`
    and `$BENCH_DATA/previews/av/.../*.webp`).
  - Copy `$BENCH_DATA/previews/` into `site/dist/previews/` as regular files
    (never symlinks, preserving `bench.yml`'s `Refuse links in the built site`
    gate) in `justfile` (`site` recipe), `site/test/fixture.ts` (and
    `site/test/run`), and `.github/workflows/bench.yml` (`build` job, guarded
    with `if [ -d "$RUNNER_TEMP/data/previews" ]` so scheduled `release/bench`
    runs keep building cleanly until `release/bench` is promoted).
  - Add typed `site/src/lib/previews.ts` reading `$BENCH_DATA/previews/manifest.json`:
    - Validate format version and fail closed if any manifest-referenced `.webp`
      file is missing from `$BENCH_DATA/previews/` (or if `BENCH_PREVIEWS_REQUIRED=1`
      and the manifest is missing).
    - Return `null` cleanly when no manifest exists (e.g., an older
      `release/bench` `pull` artifact before release promotion).
  - Document the preview asset directory and `release/bench` note in
    `publish/README.md`.
- **Tests & validation**:
  - Add `publish/test_previews.py` covering deterministic timestamp picking
    (freeze, downscale, peak-delay, and clean timelines), WebP dimensions
    (`960×270` and `1280×180`), Voice stereo waveform channel separation & gap
    detection, content-hash deduplication, and `publish pull` against a mock R2
    bucket.
  - Add `site/test/lib.test.ts` tests for `site/src/lib/previews.ts` (valid
    manifest load, missing referenced image fail-closed error, absent-manifest
    fallback) and verify `site/test/workflow.test.ts` passes unchanged.
  - Update `quest.toml` `[tests.publish]` and `[tests.site]` paths/commands if
    needed so `test_cache.py` passes cleanly.
  - Run `just check` and `just site`.

## Related

- [Redesign A/V home page with visual hero, human scorecard, and severity cues](/quest/m3/redesign-av-home-for-humans.md) - consumes A/V posters, worst-moment stills, and filmstrips on `/` and suite pages
- [Redesign A/V scenario, cell, and comparator pages with inline video and frame galleries](/quest/m3/redesign-av-scenario-and-compare.md) - consumes A/V posters, worst-moment stills, and filmstrips across scenario, cell, and comparator pages
- [Redesign Voice AI pages with audio waveforms, curated overview, and simpler bars](/quest/m3/redesign-voice-pages-for-humans.md) - consumes Voice stereo waveform envelopes on `/voice/` and Voice detail pages
