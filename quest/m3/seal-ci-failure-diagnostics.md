# [S] Seal non-score failure diagnostics on full CI measure failures

## Goal

Preserve bounded non-score diagnostic receipts whenever a full scheduled or
rehearsal `measure` run fails on the wiped CI runner (such as the Jan 1 A/V
Clean audio gate failure in `#355`), without enabling `--keep-failed`
diagnostic mode (which suppresses `index.json` and single-seeds batches),
without leaking unverified scores or raw media, and without allowing
`action=publish` to accept a failure artifact (`publish/README.md`).

## Plan

Decided 2027-01-01 (maintainer, `/quest-plan` vision backlog audit; split after
round-1 review):

- ✅ Gate this runner/workflow stage behind
  [Verify and cut over to Voice Epoch 4](/quest/m3/verify-voice-epoch-4.md)
  because adding a new `publish/ci/measure` stage is a cutover
  (`publish/README.md`) that should land after PR `#339` promotes
  `release/bench`.
- ✅ Export allowlisted failure receipts inside `runner/` *before*
  `runner/batch.py:workspace` / `runner/common.py` deletes the temporary work
  directory on failure, controlled by a dedicated `--failure-diagnostics-out`
  flag completely independent of `--keep-failed` / `Diagnostic` mode so
  successful full runs still produce publishable `index.json` bundles.

Implementation steps:

- **Failure-only receipt export in `runner/` (`runner/__main__.py`,
  `runner/voice/run.py`, `runner/batch.py`)**:
  - Add `--failure-diagnostics-out PATH` to both `python3 -m runner` and
    `python3 -m runner.voice` without setting `diagnostic = True`.
  - When a capture or grading gate fails during a full-matrix run, copy **only**
    allowlisted non-score diagnostic files from the failing cell's workspace
    into `PATH` *before* temporary workspace cleanup deletes it: `host.jsonl`,
    `impairment.report.json`, `adapter.json`, `profile.toml`, `metrics.ndjson`,
    and supervisor/adapter stderr logs—strictly **excluding** `report.json`,
    `index.json`, `comparison.mp4`, and raw Y4M/WAV media.
  - Ensure successful full runs write nothing to `PATH` and still emit
    publishable `index.json` bundles identically to today.
- **Seal and upload diagnostics on `measure` failure (`publish/ci/measure`,
  `.github/workflows/bench.yml`)**:
  - Pass `--failure-diagnostics-out "$RUNNER_TEMP/failure-diagnostics"` from
    `publish/ci/measure run`.
  - Add a `diagnostics` stage in `publish/ci/measure` invoked from
    `.github/workflows/bench.yml` (`if: failure() && !cancelled()`) that, when
    `$RUNNER_TEMP/failure-diagnostics` is non-empty, tars and seals it with
    `age --recipient "$BUNDLE_RECIPIENT"` into `diagnostics.tar.age` and
    uploads it under artifact name `diagnostics` (14-day retention, zero
    secrets on `measure`).
- **Tests & documentation**:
  - Add unit tests in `runner/test_runner.py` and `runner/test_voice.py`
    proving (a) a failed full run exports only allowlisted non-score receipts
    before workspace cleanup (never `report.json` or raw media), and (b) a
    successful full run with `--failure-diagnostics-out` still produces a
    complete publishable `index.json`.
  - Update `site/test/workflow.test.ts` to assert `measure` remains
    secret-free, `action=publish` still rejects any artifact not named `run`,
    and `diagnostics` only uploads on failure and never feeds `upload`/
    `build`/`deploy`.
  - Document the `diagnostics` failure artifact in `publish/README.md`.
- Run `just check` and `just ci`.

## Required

- [Verify and cut over to Voice Epoch 4](/quest/m3/verify-voice-epoch-4.md) - avoids introducing a new `publish/ci/measure` stage before PR `#339` cuts over and promotes `release/bench`

## Related

- [Investigate and fix Jan 1 A/V Clean audio gate failure (#355)](/quest/m3/investigate-jan-av-clean-audio-gate.md) - motivating Jan 1 failure whose wiped-runner logs lacked capture evidence
- [Harden capture, resume, and publish verification parity and anti-tamper evidence binding](/quest/m3/harden-runner-publish-verification-parity.md) - shares runner verification boundaries
