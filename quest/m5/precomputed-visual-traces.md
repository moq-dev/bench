# [M] Precompute verified visual traces in publish and remove public HTTP scraping from site builds

## Goal

Replace the site build's unverified public HTTP scraping of ~137 raw recordings
from `https://bench.moq.dev` (`site/scripts/evidence.ts`, `.github/workflows/bench.yml`)
with a tiny, deterministic `traces.json` artifact computed once at publish time
from the verified local bundle (covering every seed of every A/V and Voice
cell) and fetched directly from authenticated R2 by `publish pull`—falling back
in `publish pull` to `files.json` SHA-256-verified raw R2 reads for
already-published immutable runs that predate `traces.json`—so `bench.yml`'s
`build` job has zero circular dependency on the live Cloudflare Worker, `just
site` works directly on `publish pull` output, and Voice detail pages need zero
client-side WAV decoding.

## Plan

Decided 2027-01-02 (maintainer, `/quest-plan` 24h PR audit of `#359`):

- ✅ Emit compact `traces.json` (hundreds of KB uncompressed—or smaller with
  base64-packed `uint8` levels—covering **every** seed of every cell, vs
  ~70–80 MB of raw 48 kHz stereo WAVs) alongside `run.json` in `publish`, list
  it in `files.json`, and have `publish pull` fetch `traces.json` directly from
  R2 (using `Bucket`'s authenticated, retried S3 client). For already-published
  immutable R2 runs that predate `traces.json` (`AGENTS.md` Rule 6: never
  mutate published runs), `publish pull` fetches `files.json` + the required
  `timeline.jsonl`, `conversation.wav`, and `reply.wav` objects directly from
  R2, verifies every object's SHA-256 against `files.json`, and materializes
  `traces.json` locally into `BENCH_DATA` (rejected: keep
  `site/scripts/evidence.ts` scraping public `https://bench.moq.dev` with
  retries/hashing, which still leaves a production recovery deadlock if a bad
  Worker deploy returns 5xx and still forces browser-side WAV decoding on
  detail pages).
- ✅ Delete `site/scripts/evidence.ts`, the `bun run --cwd site evidence` step
  from `.github/workflows/bench.yml`, and raw-WAV parsing from `site/src/` once
  `site/` consumes `traces.json` exclusively—leaving one uniform trace format
  across `/video/`, `/voice/`, scenario pages, and cell pages (and eliminating
  the split-brain client-side WAV decoder previously planned in
  `quest/m5/redesign-voice-pages-for-humans.md`).

Implementation steps:

- **Precompute `traces.json` in `publish/traces.py`**:
  - Define a versioned `traces.json` schema (`format = 1`, `suite`, `run_id`,
    `cells`: per cell path -> per seed):
    - **A/V**: `stretches` (`[{from, to, size}]` using the exact `grader/video.py`
      `playout_start` / `playout_end` / `freeze` arithmetic already proved
      equivalent to `site/src/lib/video.ts:stretches()` to `5e-10`).
    - **Voice**: for each seed, store separate uplink (`conversation.wav`) and
      downlink/reply (`reply.wav`, when present) envelopes using **fixed-duration
      time buckets** (e.g., 50 ms RMS bins with `bucket_ms`, `seconds`, and
      compact base64 `uint8` or quantized `said`/`heard` arrays, never dropping
      seeds or buckets to hit an arbitrary byte cap). Fixed-duration buckets
      let overview charts resample clips of unequal duration onto a shared
      `seconds` time axis cleanly so speech always aligns with outage shading.
  - Generate `traces.json` in `publish/__main__.py:publish()` alongside
    `report.build_report(...)`, include its SHA-256 and byte length in
    `files.json`, and upload it as an immutable object before `run.json`.
  - Also emit `traces.json` in `publish preview` and `publish synthetic`
    (`publish/synthetic.py`, `publish/synthetic_voice.py`, `publish/__main__.py:lay_out()`)
    so local previews, `just site`, and `site/test/` all exercise the exact
    same `traces.json` code path.
- **Authenticated, SHA-256-verified R2 pull + legacy fallback (`publish/store.py`, `publish/__main__.py`)**:
  - Add `Bucket.read_bytes(key)` (reusing `Bucket`'s retried `boto3` client)
    and a parallel `read_all` helper in `publish/store.py`.
  - In `publish/__main__.py:pull()`:
    - For each run in `latest.json` / `voice-latest.json` (at minimum the
      newest run rendered by the site, or every run in history), read
      `<prefix>/traces.json` from R2 and write it to `output/<prefix>/traces.json`.
    - If `<prefix>/traces.json` returns 404 (immutable pre-cutover published
      run), read `<prefix>/files.json` from R2, download only the needed
      `timeline.jsonl`, `conversation.wav`, and `reply.wav` files directly from
      R2 via `Bucket.read_bytes()`, verify each downloaded payload's SHA-256
      against `files.json` (failing loud on any mismatch or missing entry),
      compute `traces.json` via `publish/traces.py`, and write it to
      `output/<prefix>/traces.json`.
- **Release cutover (`publish/README.md#promoting-a-release`)**:
  - Changing the files that `publish pull` hands to `build` (making `site/`
    require `traces.json` and removing `evidence.ts`) is a **release cutover**
    per `publish/README.md`: in `.github/workflows/bench.yml`, scheduled and
    `run` jobs run `publish pull` from `release/bench` while `build` always
    checks out `main`.
  - After this PR merges to `main` (well clear of the weekly Friday `0 8 * * 5`
    and Saturday `0 8 * * 6` crons), rehearse every cron-enabled suite on that
    `main` commit and fast-forward `release/bench` (or promote before the next
    cron) so `release/bench`'s `publish pull` always writes `traces.json`
    before `main`'s `build` runs.
- **Switch `site/` to `traces.json` and delete `site/scripts/evidence.ts`**:
  - Replace raw file reads in `site/src/lib/evidence.ts`, `site/src/lib/video.ts`,
    and `site/src/lib/voice/chart.ts` with typed, validated `traces.json`
    loading (failing closed if any `ok` cell/seed needed by a page is missing
    or malformed).
  - Delete `site/scripts/evidence.ts`, drop the `"evidence"` script from
    `site/package.json`, and remove `BENCH_DATA="$RUNNER_TEMP/data" bun run
    --cwd site evidence` from `.github/workflows/bench.yml`.
  - Update `publish/README.md` (`traces.json` artifact + `pull` behavior) and
    `site/README.md`.
- **Tests & workflow invariants**:
  - Add unit tests in `publish/test_publish.py` proving:
    - A/V `traces.py` stretches match `grader/video.py` freeze totals across
      synthetic and edge-case timelines,
    - Voice `traces.py` fixed-duration stereo RMS envelopes (both uplink
      `conversation.wav` and downlink `reply.wav`) match `wav()`/`loudness()`,
      and resampling clips of unequal duration onto a shared chart time axis
      keeps speech aligned with outage shading,
    - `publish pull` uses `traces.json` directly when present in R2,
    - `publish pull` falls back to `files.json`-verified R2 raw files when
      `traces.json` is 404, and **refuses** any SHA-256 mismatch,
    - `publish upload` records `traces.json` in `files.json` before `run.json`.
  - Update `site/test/workflow.test.ts` to assert `build` does not invoke
    network fetches against `bench.moq.dev` (`evidence`), and update
    `site/test/lib.test.ts`, `site/test/pages.test.ts`, and
    `site/test/voice.test.ts` for `traces.json`.
- Run `just check` and `just ci`.

## Required

- [Verify and cut over to Voice Epoch 4](/quest/m3/verify-voice-epoch-4.md) - freezes `publish/` and `.github/workflows/bench.yml` until the rehearsed Epoch 4 cutover completes

## Related

- [Redesign Voice AI scenario and cell pages to match the new overview](/quest/m5/redesign-voice-pages-for-humans.md) - consumes precomputed `traces.json` for instant scenario and cell waveforms without browser-side WAV decoding
- [Redesign A/V scenario, cell, and comparator pages to match the new overview](/quest/m5/redesign-av-scenario-and-compare.md) - consumes precomputed `traces.json` for scenario and cell video lines
