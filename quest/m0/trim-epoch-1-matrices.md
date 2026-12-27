# [S] Trim Epoch 1 A/V workloads and Voice uplink-blackout grid before lock

## Goal

Cut premature and redundant scenarios from both Epoch 1 matrices before the
first public publication locks them: drop A/V `workloads/` (`game-stream`,
`screen-share`) — shrinking A/V from 109 cells (327 captures) to 92 cells (276
captures, saving ~1.1 h) — and trim Voice `uplink-blackout` from 9 cells to 4
(`{500, 1500} × {mid, end}`) — shrinking Voice from 201 cells (603 captures) to
151 cells (453 captures, saving 25%).

## Plan

Decided 2026-12-27 (maintainer, `/quest-plan`):

- ✅ Cut both A/V `workloads/` and the Voice `uplink-blackout` grid (`9 → 4`
  cells) before Epoch 1 locks (rejected: drop A/V `workloads/` only; trim Voice
  blackouts only; keep both matrices unchanged). `game-stream` runs on zero MoQ
  rows until upstream decoupled playout bounds land
  ([moq-dev/moq#13803](https://github.com/moq-dev/moq/issues/13803)), and
  `{500, 1500} × {mid, end}` retains the core Voice uplink-dropout signal
  without paying for 150 extra captures (`200 ms` and `early` placements).
- ✅ Keep `[presets.*]` in `profiles/epoch-1/policy.toml` and keep all A/V
  runner/adapter `--min-latency-ms` / `--max-latency-ms` diagnostic plumbing
  intact for Epoch 2 rather than deleting working CLI controls.

Implementation steps:

1. **Drop A/V `workloads/` scenarios:** remove `game-stream` and `screen-share`
   from `profiles/epoch-1/scenarios.toml`, `[scenario_preset]` and `[duration_s]`
   in `profiles/epoch-1/policy.toml`, `runner/fixtures/tc.json`,
   `publish/catalog.json` (`suites.workloads`, `scenarios.workloads/*`, and the
   `workloads` note), and `runner/README.md` (`--suite` list). Keep
   `[presets.*]` and diagnostic `--preset` / `--min-latency-ms` /
   `--max-latency-ms` support tested and working.
2. **Trim Voice `uplink-blackout` from 9 cells to 4:** remove
   `blackout-200-early`, `blackout-200-mid`, `blackout-200-end`,
   `blackout-500-early`, and `blackout-1500-early` from
   `profiles/voice-epoch-1/policy.toml` and `runner/fixtures/tc.json`, keeping
   `blackout-500-mid`, `blackout-500-end`, `blackout-1500-mid`, and
   `blackout-1500-end` (all `pareto-*` sweeps anchor on `mid` and `end` and
   stay intact).
3. **Bump pre-launch schemas per `AGENTS.md` Rule 6:** increment A/V
   `SCHEMA_VERSION` in `grader/report.py` and Voice `SCHEMA_VERSION` in
   `grader/voice/report.py` + `profiles/voice-epoch-1/policy.toml`, and register
   the new versions in `site/src/lib/data.ts` (`KNOWN`) without adding any new
   backfill shims.
4. **Update tests and launch docs:** update matrix-count and scenario
   assertions in `runner/test_runner.py`, `runner/test_voice.py`,
   `runner/test_voice_netem.py`, `publish/test_publish.py`,
   `site/test/data.test.ts`, `site/test/pages.test.ts`, and
   `site/test/voice.test.ts`, and update the recorded cell/capture counts in
   `quest/m1/site-and-schedule.md` (92 cells / 276 captures),
   `quest/m2/voice-site-and-schedule.md` (151 cells / 453 captures), and
   `quest/m2/voice-harness/epoch-1-verify.md`.
5. Run `just check` and `just ci`.

## Hosts

- linux - netem matrix and fixture tests run on Linux

## Related

- [Publish the first A/V run and launch bench.moq.dev](/quest/m1/site-and-schedule.md) - consumes the trimmed A/V matrix
- [Publish the first Voice run on bench.moq.dev/voice](/quest/m2/voice-site-and-schedule.md) - consumes the trimmed Voice matrix
- [Rehearse the full voice-epoch-1 matrix on the runner](/quest/m2/voice-harness/epoch-1-verify.md) - rehearses the trimmed Voice matrix
- [Prune pre-launch schema shims and unused Voice catalog entries](/quest/m3/prune-prelaunch-site-shims.md) - removes obsolete schema shims after pre-launch bumps settle
- [moq-dev/moq#13803](https://github.com/moq-dev/moq/issues/13803) - decoupled playout bounds needed before latency-budgeted A/V workloads return in Epoch 2
