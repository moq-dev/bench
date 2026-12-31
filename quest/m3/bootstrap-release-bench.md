# [XS] Bootstrap, protect, and promote release/bench

## Goal

Create and protect `refs/heads/release/bench` on `moq-dev/bench` from a
rehearsed commit of `main` (measuring active A/V Epoch 1 and active Voice Epoch
3) so `.github/workflows/bench.yml`'s `run` dispatch and monthly scheduled
crons (`0 8 1 * *` A/V and `0 8 2 * *` Voice) can check out `release/bench`
without failing on a missing ref, independently of Voice Epoch 4 cutover.

## Plan

Decided 2026-12-31 (maintainer, `/quest-plan` from 2026-12-31 UTC 24h PR audit):

- ✅ Bootstrap `release/bench` now on `main` (active A/V Epoch 1 + Voice Epoch
  3) rather than blocking initial branch creation on Voice Epoch 4 cutover,
  because PR `#299` already switched `bench.yml` crons to
  `refs/heads/release/bench` and `0 8 1 * *` / `0 8 2 * *` fail immediately on
  checkout while the branch does not exist (rejected: wait for Voice Epoch 4
  cutover and let the Jan 1 A/V cron fail on missing ref).

Implementation steps:

- Verify `main` has green `just ci` on a commit carrying `publish/ci/` (after
  PR `#299`, including the bumped `moq` pin from PR `#318`).
- Dispatch default rehearsals for both cron-enabled suites against the exact
  same `main` tip on the dedicated `nixos` benchmark runner, following
  [Promoting a release](/publish/README.md#promoting-a-release):
  - `gh workflow run bench.yml -R moq-dev/bench -f action=rehearse -f suite=av`
  - `gh workflow run bench.yml -R moq-dev/bench -f action=rehearse -f suite=voice`
  - Confirm both `rehearse av` and `rehearse voice` complete with `success` on
    the exact same `headSha` (leaving the `epoch` input blank so the active
    defaults are tested).
- With maintainer approval (release/repo-settings op), complete one-time setup
  step 8 from [publish/README.md](/publish/README.md#one-time-setup):
  - Create the GitHub `Release` branch ruleset on `refs/heads/release/bench`
    enforcing `non_fast_forward` and `deletion` protection.
  - Fast-forward create `refs/heads/release/bench` at the verified `main` SHA:
    `git push origin <verified-main-sha>:refs/heads/release/bench`.
- Verify `git ls-remote origin refs/heads/release/bench` returns the verified
  SHA and the `Release` ruleset is active. Update the one-time setup note in
  `publish/README.md` if it still states that the branch does not exist yet,
  and delete this quest.
- Run `just check`.

## Related

- [Verify and cut over to Voice Epoch 4](/quest/m3/verify-voice-epoch-4.md) - subsequent Voice Epoch 4 cutover will fast-forward `release/bench` once Epoch 4 rehearses green
