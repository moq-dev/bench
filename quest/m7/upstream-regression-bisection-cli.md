# [S] Add deterministic git-bisect CLI over just quick for upstream regressions

## Goal

Add a deterministic `runner/bisect.py` CLI (exposed via `just bisect`) that
wraps `git bisect` over a local `moq-dev/moq` (or `moq-dev/kodecs`) checkout
using `nix develop --override-input moq path:<dir> --command python3 -m runner.quick ...`
on one targeted adapter, scenario, and metric predicate—translating
`ContendedHost` voids cleanly to `git bisect skip` (`exit 125`) and recording
paired metrics for every tested commit (`VISION.md` Scale Pillar #2).

## Plan

Decided 2027-01-01 (maintainer, `/quest-plan` vision backlog audit):

- ✅ Build a thin, deterministic CLI wrapper around `git bisect run` and
  `runner.quick` rather than inventing a bespoke search algorithm or
  re-implementing capture orchestration (rejected: manual commit-by-commit
  shell loops; custom bisection daemon).

Implementation steps:

- **Implement `runner/bisect.py` and `just bisect` recipe**:
  - Accept `--repo <path>` (local `moq` checkout), `--good <rev>`, `--bad <rev>`,
    `--suite av|voice`, `--adapter <row>`, `--scenario <name>` (or `--profile`),
    `--metric <dot.path>` (e.g. `video.freeze_pct`, `video.vmaf.mean`,
    `audio.audio_coverage_pct`, `uplink.wer`), and `--threshold <op><val>` (or
    `--clean-gate` to bisect Clean-gate failures like `#355`), plus optional
    `--out <dir>` (default `.tmp/bisect`).
  - Provide a `--step` subcommand suitable for `git bisect run`:
    1. Resolve `HEAD` in `--repo`, run `bun install` inside `--repo` only when
       its `bun.lock` differs from the pinned shell lock, and invoke
       `nix develop --override-input moq path:<repo>` on the targeted single
       cell into `<out>/<sha>/` (preserving full netem, runtime manifest, and
       Clean gates; never writing `index.json`).
    2. Exit `125` (`git bisect skip`) on build failure or `ContendedHost` void
       so host noise never misclassifies a commit as good or bad; exit `0`
       (good) or `1` (bad) strictly from the verified `report.json` metric or
       Clean gate result.
    3. Append every tested SHA's outcome and paired metrics (coverage, freeze,
       silence, latency, quality) to `<out>/bisect.jsonl` and print a compact
       paired table when `git bisect` identifies the first bad commit.
- **Tests & documentation**:
  - Add `runner/test_bisect.py` with a temporary local git repo and fake
    runner stub verifying exit-code mapping (`0` good, `1` bad, `125` on
    `ContendedHost` or build error), predicate parsing, paired JSONL logging,
    and clean `git bisect reset` on abort.
  - Register `runner/test_bisect.py` in `quest.toml` (`[tests.runner]`) and
    document `just bisect` in `runner/README.md`.
- Run `just check` and `just ci`.

## Related

- [Add nightly upstream quick tracking workflow for moq-dev/moq](/quest/m7/nightly-upstream-quick-tracking.md) - detects upstream regressions nightly that `just bisect` then pinpoints
- [Investigate Jan 1 A/V Clean audio gate failure and seal CI failure forensics](/quest/m3/investigate-jan-av-clean-audio-gate-and-ci-forensics.md) - `--clean-gate` bisects Clean-gate regressions directly
