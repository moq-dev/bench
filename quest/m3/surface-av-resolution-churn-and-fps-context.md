# [S] Surface resolution mix, encoder disclosure, rung churn, and FPS-cap context in A/V reports and site

## Goal

Surface already-recorded per-seed diagnostic context — resolution mix,
per-rung publisher `keyframes`/`skipped`/`bytes` counts, sender layer FPS
targets (e.g. LiveKit's 20 fps lower rungs), and a clear CPU software H.264
encoder/decoder disclosure (keyed to each cell's observed sender/receiver
codecs on the GPU-less host) — in `results.md` and `site/` without mutating
published Epoch 1 `run.json` schemas (`1: [14]`) or fetching `adapter.json`
during static builds, so anomalies like 180p lock-in (`VMAF 26–34`), ABR
keyframe thrashing (`130` keyframes / `47 MB` wasted), `@moq/publish`
keyframe storms (`318` keyframes / `886` skipped), software rate-control
differences, and LiveKit's `66%` 20 fps `frames_received_pct` are immediately
self-explanatory.

## Plan

Decided 2027-01-01 (agent, `/quest-plan` from A/V Epoch 1 diagnostic analysis of
run `2026-12-29T2219Z-588435b`):

- ✅ Preserve published Epoch 1 `run.json` schema `14` (`AGENTS.md` Rule 6) and
  keep static builds (`publish pull`, `site/src/lib/method.ts`) strictly on
  `run.json`: static `results.md` and static site views read `run.json` fields
  (`resolutions`, `encoder`, `decoder`, `layers`, `notes`), while per-rung
  `keyframes`/`skipped` and layer FPS targets from `adapter.json` load lazily
  in the browser on cell drill-downs via the existing `extras()` path (and
  appear in `results.md` only when generated from a full local bundle that
  contains `adapter.json`).
- ✅ Keep all presentation neutral and purely factual (`AGENTS.md` Rule 7):
  word encoder/decoder disclosures strictly by which end encodes/decodes in
  each cell (e.g. `moq-js-direct` encodes with Rust `kodecs-h264` in receiver
  mode and Chromium software OpenH264 via WebCodecs in sender mode; Chromium
  WebRTC encodes with OpenH264 and decodes with FFmpeg) and derive per-cell
  labels from the runtime-observed `encoder` and `decoder` fields (rejected:
  hardcoding stack-to-codec mappings, or hiding 20 fps frame drops by altering
  `frames_received_pct` formulas).
- ✅ Coordinate with `quest/m3/redesign-av-home-for-humans.md`: place the
  software-encoding note inside the home redesign's existing methodology drawer
  and compact per-row encoder metadata on overview pages (no extra above-the-fold
  banner on `/` or `/livetok-parity/`), and surface it prominently on scenario
  and cell drill-down headers.

Implementation steps:

- **Publisher (`publish/report.py`, `publish/catalog.json`)**:
  - Update the A/V encoder note in `publish/catalog.json` (and `results.md`
    methodology section) to state clearly that GPU-less host runs force CPU
    software H.264 encoding (pure-Rust `kodecs-h264` when Rust `moq` encodes;
    Chromium software `OpenH264` when Chromium WebRTC or `--disable-gpu`
    WebCodecs encodes, with `FFmpeg` / `WebCodecs VideoDecoder` decoding)
    rather than hardware encoders.
  - In `publish/report.py`, render compact resolution share (from `run.json`
    seed `resolutions`), observed `encoder` / `decoder`, and sender rung FPS
    context (from `run.json` `layers` / catalog note) in `results.md`, and add
    per-rung `keyframes`/`skipped` columns when generating from a full bundle
    directory that includes `adapter.json` (gracefully omitted on pulled
    `run.json`-only reports).
- **Site (`site/src/`)**:
  - Display each cell's observed `encoder` / `decoder` (clarifying that
    `WebCodecs VideoEncoder` under `--disable-gpu` is Chromium software
    OpenH264) and resolution distribution from `run.json` in progressive
    disclosure details on scenario views and cell drill-downs, aligning overview
    placement with `quest/m3/redesign-av-home-for-humans.md`.
  - Extend the browser-side `extras()` drill-down loader (`site/src/lib/method.ts`)
    to surface per-rung `frames` / `keyframes` / `skipped` / `bytes` from
    `adapter.json` (`publisher_reports[-1].renditions` / `ladder`) and declared
    sender rung FPS (e.g. LiveKit `h180`/`h360` at 20 fps) without adding any
    static-build dependency on `adapter.json`.
  - Add unit tests in `publish/test_publish.py` and `site/test/` covering
    `run.json`-only pulled reports vs full-bundle reports, `moq-js-direct`
    sender-vs-receiver encoder asymmetry, keyframe-storm / zero-decoded-720p
    thrash fixtures, and LiveKit 20 fps rung context.
- Run `just check`.

## Required

- [Verify and cut over to Voice Epoch 4](/quest/m3/verify-voice-epoch-4.md) - freezes shared publisher inputs until the rehearsed Voice Epoch 4 cutover completes

## Related

- [Redesign A/V home and overview pages for humans](/quest/m3/redesign-av-home-for-humans.md) - aligns overview methodology drawer and per-row metadata without adding an above-the-fold banner conflict
- [Redesign A/V scenario and compare pages for scannability and progressive disclosure](/quest/m3/redesign-av-scenario-and-compare.md) - coordinates progressive disclosure layout on A/V scenario pages
- [Add per-phase dynamic metrics for stepped A/V scenarios in Epoch 2](/quest/m4/av-epoch-2-phase-metrics-and-recovery.md) - adds per-phase resolution and latency breakdowns in Epoch 2
