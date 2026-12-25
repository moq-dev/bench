# [S] Annotate trends with component versions and emit run-over-run regression diffs

## Goal

Make longitudinal performance changes immediately attributable and auditable by
marking component version changes (`moq`, `moq-relay`, `chromium`, `livekit`,
`mediasoup`) directly on `bench.moq.dev` trend charts and adding
`python3 -m publish diff` to emit machine-readable and Markdown run-over-run
regression summaries in CI.

## Plan

Decided 2026-12-25 (maintainer, `/quest-plan`):

- ✅ Annotate `Trends.astro` with component version-change markers and emit
  non-overlapping seed-range run-over-run diffs (`diff.json` / `diff.md`) into
  GitHub Actions Job Summaries on publish, separating objective completeness
  regressions from neutral trade-off shifts (`AGENTS.md` Rule 7).

Implementation steps:

1. **Add component version-change markers to Trends (`site/`)**:
   - Extend `Point` in `site/src/lib/trend.ts` to include each adapter's
     observed `versions: Record<string, string> | null` from `run.adapters`
     (per-run, per-adapter) and add a helper returning version transitions
     between consecutive runs within the same epoch/schema segment.
   - Update `site/src/scripts/trends.ts` to render subtle vertical tick markers
     and labels where any component pin changed (e.g., `moq` SHA or `chromium`
     version bump) and include exact `old -> new` component version deltas in
     the hover tooltip and accessible trend table.

2. **Add `python3 -m publish diff` and CI Job Summary integration**:
   - Add `publish/diff.py` and subcommand
     `python3 -m publish diff <old-run.json> <new-run.json> [--out-json PATH] [--out-md PATH]`.
   - Refuse comparing runs with mismatched `suite`, `epoch`, or
     `schema_version` (per `AGENTS.md` Rule 6).
   - Compare every shared cell and metric, flagging shifts where the two runs'
     seed `[min, max]` intervals do not overlap (or where a metric transitioned
     between measured and `null`).
   - Partition output into **Component pin changes**, **Objective delivery
     completeness shifts** (`objective: true` metrics), and **Neutral trade-off
     shifts** (always pairing each metric with its catalog `with` metrics).
   - Wire `publish diff` into `.github/workflows/bench.yml`'s `upload` job to
     compare the newly uploaded run against the previous entry in `latest.json`
     / `voice-latest.json` (when present) and append `diff.md` to
     `$GITHUB_STEP_SUMMARY` (coordinating cleanly with open PR #129 if not yet
     merged).

3. **Verify**:
   - Add unit tests in `publish/test_publish.py` (incompatible epoch/schema
     rejection, overlapping vs non-overlapping seed ranges, paired metrics in
     `diff.md`), `site/test/lib.test.ts` (version transition detection), and
     `site/test/workflow.test.ts`.
   - Run `just check` and `just ci`.

## Related

- [Publish the first A/V run and launch bench.moq.dev](/quest/m1/site-and-schedule.md) - supplies baseline runs for future monthly diffs
- [Generate static SVG charts, overlaid timelines, and summary reports in publish](/quest/m1/publish-static-reports.md) - shares `publish/` reporting patterns
