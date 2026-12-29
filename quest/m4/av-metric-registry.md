# [S] Extend the declarative metric and epoch registry to A/V

## Goal

Apply the single declarative metric & epoch registry pattern from
`/quest/m3/voice-metric-registry.md` to A/V (`profiles/av/schema.toml` +
`profiles/av/epochs.toml` with active Epoch 1, staged Epoch 2, and `--epoch`
selection), driving `grader/report.py`, `runner/{bundle,matrix,quick}.py`,
`publish/{catalog.json,run.py,report.py,synthetic.py}`, and
`site/src/lib/{data.ts,views.ts}` from one source of truth without altering
immutable Epoch 1 outputs.

## Plan

Decided 2026-12-28 (maintainer, `/quest-plan`):

- ✅ Gate the A/V registry on `/quest/m1/site-and-schedule.md` to respect the
  Epoch 1 pre-launch freeze while landing the Voice registry first in
  `quest/m3/` (rejected: touch A/V Epoch 1 schemas before launch; keep A/V
  metric definitions duplicated across 10 files).

Implementation steps:

- **Create the A/V registry** (`profiles/av/schema.toml` and
  `profiles/av/epochs.toml`):
  - Declare every A/V metric once (key, type/bounds, unit, `better`,
    `objective`, `scale`, `short`, `dynamic`, `with` pairing invariants,
    table group & display order, `publish/report.py` columns/scales, and
    `runner/quick.py` inclusion).
  - Declare Epoch 1 (`active = 1`, immutable `profiles/epoch-1/`) and support
    staged Epoch 2 (`profiles/epoch-2/`) via `--epoch` in `runner/__main__.py`
    so `quest/m4/` Epoch 2 work needs no ad-hoc epoch selector shim.
- **Drive A/V consumers from the registry**:
  - Update `grader/report.py`, `runner/bundle.py`, `runner/matrix.py`,
    `runner/quick.py`, `publish/run.py`, `publish/report.py`,
    `publish/synthetic.py`, `site/src/lib/data.ts`, and `site/src/lib/views.ts`
    to read metric definitions, `with` pairings, and table layouts from the
    registry / `run.json` rather than parallel hardcoded dicts and TS tables.
  - Ensure `publish/report.py` and `site/` render retained Epoch 1 runs
    alongside future Epoch 2 runs seamlessly (`AGENTS.md` Rule 6).
- **Validation**:
  - Verify existing Epoch 1 synthetic and published `run.json` fixtures pass
    unchanged and produce identical site HTML/JSON outputs.
  - Add a unit test proving a staged Epoch 2 metric addition propagates through
    validation, `publish`, and `site` without editing consumer table arrays.
  - Run `just check` and `just ci`.

## Required

- [Publish the first A/V run and launch bench.moq.dev](/quest/m1/site-and-schedule.md) - respects the A/V Epoch 1 pre-launch freeze

## Hosts

- linux - A/V grader, runner, publish, and site tests run on Linux

## Related

- [Replace scattered Voice metric and epoch definitions with a single declarative registry](/quest/m3/voice-metric-registry.md) - establishes the registry format first on Voice
- [Epoch 2 TCP playback and anti-bypass plumbing](/quest/m4/epoch-2-tcp-playback-plumbing.md) - uses the `--epoch` staged Epoch 2 selector
