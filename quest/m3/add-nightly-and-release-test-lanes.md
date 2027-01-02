# [S] Add the nightly and release test lanes

## Goal

Give expensive tests somewhere to run that is not a `main` merge: a secret-free
Sun–Thu `nightly-tests` job in `bench.yml`, and a full-tree Linux
`just ci-release` that every `release/*` promotion must pass. No suite changes
tier here, so this lands first and the quests that move suites out of `gate`
proceed in parallel behind it.

## Plan

Decided 2027-01-02 (maintainer, `/quest-plan` for Vision update
`kixel-ai/quest#3220`): slow proofs and heavy live suites block the release, not
`main` merges. Kept apart from the suite splits so no suite can leave `gate`
before something else runs it (rejected: burying the lane inside the
live-matrix split, which would hold every small split behind the largest one).

- **`just ci-release`**: run `quest test --tier release-gate --all "$@"`, which
  includes `pr`, `gate` and `nightly`, and keep the unconditional non-Linux
  refusal that `just ci` has today.
- **Promotion requires it**:
  - `.githooks/pre-push` reads the pushed refs from stdin and runs
    `just ci-release` when any remote ref is under `refs/heads/release/`, else
    `just ci`. Draft checkpoints never skip it for a release ref.
  - Replace `just ci` with `just ci-release` as the promotion condition in
    `publish/README.md` and in the release clause of `AGENTS.md`.
  - Test the hook with a stubbed `just` for a branch push, a release push, a
    mixed push and a draft checkpoint.
- **`nightly-tests` job in `.github/workflows/bench.yml`**:
  - Add the `0 8 * * 0-4` cron and an `action=nightly` dispatch. Keep one
    scheduled workflow, the `public-bench` runner group limited to `bench.yml`,
    and `concurrency: { group: bench, cancel-in-progress: false, queue: max }`,
    so tests never share the machine with a measurement or displace one.
  - Run on `[self-hosted, public-bench, nixos]` from `main` with
    `permissions: { contents: read }` and no secrets:
    `nix run --inputs-from . quest -- test --tier nightly --all`. The flake
    already pins `quest`, and `nix.kixel.quest` serves its binary. The dev shell
    does not contain it.
  - Exclude both nightly triggers from `measure`, `upload`, `build` and
    `deploy` explicitly, **including re-runs**: today `upload` runs for any
    attempt after the first that is not a rehearsal, so re-running a failed
    nightly would otherwise reach the publish environment.
- **Workflow contract** (`site/test/workflow.test.ts`): accept the `0-4` cron,
  which today's single-day pattern rejects. Keep asserting that only Friday and
  Saturday name a suite. Evaluate every job's `if` for both nightly triggers on
  attempts 1 and 2, and prove that only `nightly-tests` runs and holds no secret.
  Update the `publish/README.md` line saying only `measure` names the runner's
  labels.
- **Verification**: run `just check`, `just ci` and `just ci-release` on Linux.
  After merge, dispatch `action=nightly` once and confirm that it passes and that
  no publishing job ran.

## Hosts

- linux - `just ci-release` runs every live netns suite

## Required

- [Verify and cut over to Voice Epoch 4](/quest/m3/verify-voice-epoch-4.md) - freezes `.github/workflows/bench.yml` and the promotion steps until the Epoch 4 cutover is promoted

## Related

- [Decouple A/V and Voice cache scopes and eliminate redundant pre-push runs](/quest/m3/decouple-suite-cache-scopes-and-drop-all-from-ci.md) - drops `--all` from `just ci` once this covers the full tree
- [Move heavy multi-scenario live netem matrices to async nightly and release-gate tiers](/quest/m3/tier-heavy-live-matrices-and-calibration-async.md) - moves the heaviest suites onto this lane
- [Add nightly upstream quick tracking for moq-dev/moq](/quest/m7/nightly-upstream-quick-tracking.md) - adds the `quick` job to this schedule
