# [S] Bring the grader, voice-corpus, and publish unit tests under 20 s

## Goal

`grader.test_golden`, `grader.test_voice` and `publish.test_publish` each have a p50 under 20 s on `azure-arm` and
`desktop`, keeping every assertion, determinism check and coverage guarantee, with at most 1.2 GiB of memory per suite.

## Plan

Independent cases already run in pools of at most 4 processes. Run alone on `desktop` (2026-12-28, one run each),
`grader` takes 35 s with 1126 MB, `publish` 28 s with 602 MB, and `voice-corpus` 21 s with 397 MB.
All three at once on a loaded `azure-arm` take 63, 35 and 39 s.

- `grader`: the 70 s full scan in `LongAlignment` is one unsplittable job and sets the floor. Each step takes the
  maximum of the whole correlation up to four times (`_peaks` in `grader/voice/align.py`). Make that cheaper only with
  identical matches. Most other tests still run one after another.
- `publish`: profile the per-test uploads through boto3 first, then `impairment()` in `publish/synthetic.py`, whose
  wire series and verdict are unique to each seed. Hoisting its per-profile lookups saved only 2%.
- Keep `FullMatrix` unmarked and `Reports` marked, each with its own bundles (`publish/run.py` refuses a mix).

## Hosts

- linux - FFmpeg, VMAF, ViSQOL, and libopus unit test timing and verification run on Linux

## Related

- [Narrow quest.toml cache scopes, serialize Cargo builds, and tier live suites](/quest/m3/narrow-test-cache-and-tier-live-suites.md) - complements faster unit tests with narrower cache invalidation
