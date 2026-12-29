# [M] Replace scattered Voice metric and epoch definitions with a single declarative registry

## Goal

Eliminate the ~47-file shotgun surgery required for Voice metric and epoch
changes by introducing one declarative Voice metric & epoch registry
(`profiles/voice/schema.toml` + `profiles/voice/epochs.toml` with `--epoch`
selection for active vs. staged epochs), driving `grader/voice/{report,calibrate}.py`,
`runner/voice/`, `runner/quick.py`, `publish/{voice.py,report.py,synthetic_voice.py}`,
`site/src/lib/voice/`, `quest.toml`, and `test_cache.py` from it while
preserving retained Voice Epochs 1–3 and existing `barge-in` scorer plumbing.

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
  - Declare Voice epochs (`active = 3`, plus optional `staged`, schema version,
    and policy path) in `profiles/voice/epochs.toml`, and add `--epoch` to
    `runner/voice/run.py` and `grader/voice/calibrate.py` (replacing the
    hardcoded `profiles/voice-epoch-3/policy.toml` in `grader/voice/calibrate.py`
    and `runner/voice/matrix.py`).
  - Update `justfile`, `quest.toml` (`[tests.voice-corpus]` and
    `[tests.voice-corpus-live]` paths), and `test_cache.py` so edits under
    `profiles/voice/**` and any `profiles/voice-epoch-*/**` invalidate cached
    grader tests automatically without editing `quest.toml` on every epoch
    bump.
- **Drive every Voice consumer from the registry**:
  - `grader/voice/report.py`: replace manual per-metric validation ladders with
    schema-driven validation while retaining full compatibility with published
    Voice Epochs 1–3 (`schema_version` 1–20) and keeping the existing
    `barge-in` scorer, validation, and calibration code intact for the planned
    `0.23` barge-in epoch (`quest/m2/README.md`, `VISION.md`).
  - `publish/voice.py` & `publish/report.py`: generate metric definitions,
    `with` checks, table groups/order, and `COLUMNS`/`CALLER`/`ANSWER`/`SCALE`
    from the registry, embed resolved table metadata into new `run.json`
    bundles, and fall back to `profiles/voice/schema.toml` keyed by `(epoch,
    schema_version)` when rendering retained Epoch 1–3 `run.json` files that
    were published without embedded table metadata or `kinds`/`not` tags.
  - `site/src/lib/data.ts` & `site/src/lib/voice/run.ts`: read `TABLES`,
    `with` pairings, and epoch/schema acceptance from `run.json` (with
    registry fallback for retained Epochs 1–3) instead of duplicating metric
    lists and version numbers in TS.
  - `runner/quick.py` & `publish/synthetic_voice.py`: derive Voice summary keys
    and synthetic metric stubs from the registry instead of parallel hardcoded
    lists.
- **Validation**:
  - Test against real retained Voice Epoch 1–3 `run.json` fixtures (without
    embedded table metadata) to verify `publish/report.py` and `site/` render
    them identically alongside new registry-backed bundles.
  - Add a regression test asserting that adding a test metric in `schema.toml`
    propagates automatically to validation, `publish/voice.py`,
    `publish/report.py`, and `site/` without editing consumer tables, and that
    `grader/voice-calibrate --epoch` loads the selected epoch's policy.
  - Run `just check` and `just ci`.

## Hosts

- linux - Voice grader, calibrator, runner, publish, and site tests run on Linux

## Related

- [Extend the declarative metric and epoch registry to A/V](/quest/m4/av-metric-registry.md) - applies the same registry architecture to A/V once Epoch 1 launches
- [Voice Epoch 4: fix timing pilot collision and month abbreviations](/quest/m3/voice-epoch-4-pilot-and-normalizer.md) - first consumer of the staged Voice Epoch 4 registry
- [Voice Epoch 4: add deterministic per-seed blackout offsets](/quest/m3/voice-epoch-4-blackout-offsets.md) - staged Voice Epoch 4 consumer
- [Voice Epoch 4: enforce shipped-only nat-rebind and score non-recovery](/quest/m3/voice-epoch-4-nat-rebind.md) - staged Voice Epoch 4 consumer
- [Voice Epoch 4: centralize agent-side uplink arrival and playout clocks](/quest/m3/voice-epoch-4-agent-clocks.md) - staged Voice Epoch 4 consumer
- [Voice Epoch 4: unify browser AEC room and recalibrate echo scenario](/quest/m3/voice-epoch-4-aec-room.md) - staged Voice Epoch 4 consumer
