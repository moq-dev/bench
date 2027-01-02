# [S] Add deterministic git-bisect CLI over runner cells for upstream MoQ regressions

## Goal

Add a deterministic `runner/bisect.py` CLI (exposed via `just bisect`) that
wraps `git bisect` over a local `moq-dev/moq` checkout using
`nix develop --override-input moq path:<dir>` against a single targeted cell of
`python3 -m runner` (A/V) or `python3 -m runner.voice` (Voice) and a metric or
Clean-gate predicate—translating build failures and `ContendedHost` voids
cleanly to `git bisect skip` (`exit 125`) and recording paired metrics for
every tested commit (`VISION.md` Scale Pillar #2).

## Plan

Decided 2027-01-01 (maintainer, `/quest-plan` vision backlog audit; refined
after round-1 review):

- ✅ Scope this CLI cleanly to `moq-dev/moq` checkouts (which provide the `moq`
  flake input required by `flake.nix:72–82,105`; bisecting an upstream
  `kodecs` commit requires pinning or overriding `kodecs` inside the `moq`
  checkout itself rather than substituting a `kodecs` repo for the `moq` flake
  input).
- ✅ Invoke `python3 -m runner` / `python3 -m runner.voice` directly with
  single-cell filters (`--adapter`, `--scenario` / `--profile`, `--mode`,
  `--seed 1`) rather than `runner.quick` (which has no `--scenario`/`--profile`
  filter and always executes its full fixed cell set).

Implementation steps:

- **Implement `runner/bisect.py` and `just bisect` recipe**:
  - Accept `--repo <path>` (local `moq-dev/moq` checkout), `--good <rev>`,
    `--bad <rev>`, `--suite av|voice`, `--adapter <row>`, `--scenario <name>`
    (A/V) or `--profile <name>` (Voice), optional `--mode sender|receiver`,
    `--seed <1|2|3>` (default `1`), and either `--metric <dot.path>` +
    `--threshold <op><val>` (e.g. `video.freeze_pct <= 5`,
    `video.vmaf.mean >= 85`, `audio.audio_coverage_pct >= 98`, `uplink.wer <= 0.1`)
    or `--clean-gate` (to bisect Clean-gate failures like `#355`), plus
    optional `--out <dir>` (default `.tmp/bisect`).
  - Provide a `--step` subcommand suitable for `git bisect run`:
    1. Resolve `HEAD` in `--repo`, run `bun install` inside `--repo` only when
       its `bun.lock` differs from the pinned shell lock, and invoke
       `nix develop --override-input moq path:<repo>` on the single filtered
       cell (`python3 -m runner` for A/V or `python3 -m runner.voice` for
       Voice) into `<out>/<sha>/` (preserving full netem, runtime manifest, and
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
    runner stub verifying single-cell CLI invocation, exit-code mapping (`0`
    good, `1` bad, `125` on `ContendedHost` or build error), predicate parsing,
    paired JSONL logging, and clean `git bisect reset` on abort.
  - Register `runner/test_bisect.py` in `quest.toml` (`[tests.runner]`) and
    document `just bisect` in `runner/README.md`.
- Run `just check` and `just ci`.

## Required

- [Verify and cut over to Voice Epoch 4](/quest/m3/verify-voice-epoch-4.md) - freezes `quest.toml`, `justfile`, and `runner/` until the rehearsed Epoch 4 cutover completes

## Related

- [Add nightly upstream quick tracking for moq-dev/moq](/quest/m7/nightly-upstream-quick-tracking.md) - detects upstream regressions nightly that `just bisect` then pinpoints
- [Investigate and fix Jan 1 A/V Clean audio gate failure (#355)](/quest/m3/investigate-jan-av-clean-audio-gate.md) - `--clean-gate` bisects Clean-gate regressions directly
