# [M] Replace scattered Voice metric and epoch definitions with a single declarative registry

## Goal

Eliminate the ~47-file shotgun surgery required for Voice metric and epoch
changes by introducing one declarative Voice metric & epoch registry
(`profiles/voice/schema.toml` + `profiles/voice/epochs.toml` with `--epoch`
selection for active vs. staged epochs), driving `grader/voice/report.py`,
`runner/voice/`, `runner/quick.py`, `publish/{voice.py,report.py,synthetic_voice.py}`,
and `site/src/lib/voice/` from it, preserving retained Voice Epochs 1–3, and
deleting dead `barge-in` code.

## Plan

Decided 2026-12-28 (maintainer, `/quest-plan`):

- ✅ Build the single declarative registry for Voice first in `quest/m3/`
  (unblocked by the A/V Epoch 1 pre-launch freeze) so the batched Voice Epoch 4
  reset builds on it instead of repeating PR `#257`'s 47-file churn; extend the
  same pattern to A/V after `m1/site-and-schedule.md` lands (rejected: defer
  registry until after Voice Epoch 4; touch A/V Epoch 1 schemas before launch).

Implementation steps:

- **Create a single Voice registry** (`profiles/voice/schema.toml` and
  `profiles/voice/epochs.toml`):
  - Declare every Voice metric once: key, value type/bounds, unit, `better`,
    `objective`, `scale`, `short`, `with` pairing invariants (`AGENTS.md` Rule
    6), scenario `kinds`/`not` applicability, table group & display order,
    `publish/report.py` column/scale flags, `runner/quick.py` inclusion, and
    `since_schema` version.
  - Declare Voice epochs (`active` + optional `staged`, schema version, policy
    path) in `profiles/voice/epochs.toml` and add `--epoch` to
    `runner/voice/run.py` so staged epochs (such as Voice Epoch 4) run cleanly
    without editing `justfile`, `quest.toml`, or hardcoded `voice-epoch-N` paths
    in `runner/voice/matrix.py`.
- **Drive every Voice consumer from the registry**:
  - `grader/voice/report.py`: replace manual per-metric validation ladders with
    schema-driven validation while retaining full compatibility with published
    Voice Epochs 1–3 (`schema_version` 1–20 once PR `#257` lands).
  - `publish/voice.py` & `publish/report.py`: generate metric definitions,
    `with` checks, table groups/order, and `COLUMNS`/`CALLER`/`ANSWER`/`SCALE`
    from the registry, embed resolved table metadata into `run.json`, and allow
    `publish report` to render any retained epoch from its own `run.json`.
  - `site/src/lib/data.ts` & `site/src/lib/voice/run.ts`: read `TABLES`,
    `with` pairings, and epoch/schema acceptance from `run.json` + the shared
    registry instead of duplicating metric lists and version numbers in TS.
  - `runner/quick.py` & `publish/synthetic_voice.py`: derive Voice summary keys
    and synthetic metric stubs from the registry instead of parallel hardcoded
    lists.
- **Delete dead `barge-in` code**:
  - Remove unreachable `barge-in` scoring, validation, calibration, and
    synthetic paths from `grader/voice/score.py` (`_barge_in_metrics`,
    `barge_in_onset_ms`), `grader/voice/report.py`, `grader/voice/calibrate.py`,
    `grader/test_voice.py`, and `publish/voice.py` (zero `barge-in` scenarios
    exist in any `profiles/voice-epoch-*/policy.toml`). Keep validation
    compatible with any retained published Voice Epoch 1–3 `report.json` that
    contains null `barge_in_*` / `post_interrupt_*` fields.
- **Validation**:
  - Verify existing Voice Epoch 1, 2 (and 3 if PR `#257` has landed) `run.json`
    fixtures still parse, validate, report, and build the site identically.
  - Add a regression test asserting that adding a test metric in `schema.toml`
    propagates automatically to validation, `publish/voice.py`,
    `publish/report.py`, and `site/` without editing consumer tables.
  - Run `just check` and `just ci`.

## Hosts

- linux - Voice grader, runner, publish, and site tests run on Linux

## Related

- [Extend the declarative metric and epoch registry to A/V](/quest/m4/av-metric-registry.md) - applies the same registry architecture to A/V once Epoch 1 launches
- [Voice Epoch 4: fix timing pilot collision and month abbreviations](/quest/m3/voice-epoch-4-pilot-and-normalizer.md) - first consumer of the staged Voice Epoch 4 registry
- [Voice Epoch 4: enforce shipped-only nat-rebind, per-seed blackout offsets, and harness-owned clocks](/quest/m3/voice-epoch-4-rebind-and-clocks.md) - staged Voice Epoch 4 consumer
- [Voice Epoch 4: unify browser AEC room and recalibrate echo scenario](/quest/m3/voice-epoch-4-aec-room.md) - staged Voice Epoch 4 consumer
