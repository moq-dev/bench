# [S] Make Voice grading fail-closed, stamp A/V atomically, and lock published epochs

## Goal

Eliminate silent missing-input fallbacks in `grader/voice/score.py` and
`grader/audio.py` (including silent Epoch 1 pilot-parameter defaults ahead of
Voice Epoch 4), make A/V fixture stamping atomic in `grader/stamp.py`, and add a
PR-tier SHA-256 immutability lock (`profiles/LOCK.json`) preventing accidental
retroactive edits to published historical epochs (`AGENTS.md` Rules 4 and 6)
without changing any Epoch 1 or Voice Epoch 3 scores.

## Plan

Grounded in audit of `grader/voice/score.py`, `grader/audio.py`,
`grader/stamp.py`, `runner/voice/run.py`, `profiles/`, and `site/src/lib/data.ts`:

- `grader/voice/score.py:575-667` silently substitutes defaults when required
  capture inputs or metadata keys are missing:
  - Missing `metadata.json` silently becomes `{}` with `scenario = "clean"`.
  - Missing `timestamps.json` silently passes `timestamps=None` to `_clock()`,
    which fabricates a zero-latency perfect 48 kHz clock (`np.arange(samples) /
    48, 0.0`).
  - Missing `downlink.wav` silently omits the `downlink` section on non-AEC
    scenarios (and `grader/voice/report.py:validate()` permits a report with
    only `uplink`).
  - Missing `burst_origin_ms` silently defaults to `clock_origin_ms`.
  - In `aec`, missing `far_lead_ms` silently **skips `_check_far_lead()`**, and
    missing `acoustic_delay_ms` / `enr_db` silently default to `0`.
  - In `nat-rebind`, missing `word_timestamps_ms` silently fabricates uniform
    word timings, and both `rebind_ms` and legacy `ip_rebind_ms` are accepted.
- `grader/audio.py:55` (`pilot()`) silently defaults `{}` / `None` to
  `pilot_seed=1`, `pilot_amplitude=400`, and 8-sample (6 kHz) chips. Once Voice
  Epoch 4 introduces a coprime pilot (`quest/m3/voice-epoch-4-pilot-and-normalizer.md`),
  any caller passing `{}` (such as `adapters/voice_live.py:153`) would silently
  use the wrong epoch's pilot.
- `grader/stamp.py:173-199` (`stamp()`) writes A/V `video.y4m` and `audio.wav`
  directly into `output` non-atomically (unlike `stamp_voice()`, which stages in
  a temp directory and atomically renames), so an interrupted stamp leaves
  truncated fixtures on disk.
- Nothing in the test suite enforces `AGENTS.md` Rule 6 immutability for
  already-published historical epochs (`profiles/voice-epoch-1/policy.toml`,
  `profiles/voice-epoch-3/policy.toml`, and `profiles/epoch-1/` once launched;
  note `voice-epoch-2` was cancelled twice before publication and never
  published to R2):
  a retroactive edit passes every test because `runner/fixtures/tc.json` checks
  only the currently active epoch.

Decided 2026-12-29 (afk, /quest-afk):

- ✅ Make `grader/voice/score.py:grade()` strictly fail-closed on missing
  `metadata.json`, `timestamps.json`, `downlink.wav`, `downlink_timestamps.json`,
  `burst_origin_ms`, full `aec` parameters (`far_lead_ms`, `acoustic_delay_ms`,
  `enr_db`, `rir_asset_id`, `render_tap is True`), `word_timestamps_ms` on
  `nat-rebind`, canonical `rebind_ms` (removing the duplicate `ip_rebind_ms`
  alias), and explicit pilot metadata in `corpus.json`, while keeping explicit
  synthetic-clock helpers strictly inside unit tests (rejected: preserve silent
  defaults in production `grade()` for test convenience).
- ✅ Require `downlink.wav` to exist in `grade()` (supporting an explicit empty
  `downlink.wav` only when Voice Epoch 4 non-recovered `nat-rebind` explicitly
  opts in through the persisted non-recovery evidence contract defined by
  [Voice Epoch 4: shipped-stack nat-rebind non-recovery with live netem coverage](/quest/m3/voice-epoch-4-nat-rebind.md),
  without relying on unpublished `metadata.json`) and
  require `uplink` + `downlink` in `grader/voice/report.py:validate()` for
  current schema versions (rejected: allow missing `downlink` silently; depend
  on reverted `#278`'s unpublished `metadata.rebind_outage` flag).
- ✅ Lock only **actually published** historical epoch files via a checked-in
  `profiles/LOCK.json` verified in PR-tier tests (`voice-epoch-1`,
  `voice-epoch-3`, and `epoch-1` once `m1/site-and-schedule.md` launches —
  explicitly **excluding** unpublished `voice-epoch-2`, whose workflow runs
  `52381624459` and `52406811075` were cancelled before publication) and
  cross-check active epoch/schema constants against `profiles/`, `grader/`, and
  `site/src/lib/data.ts` (rejected: lock unpublished `voice-epoch-2` as if
  published; rely on code review alone).

Implementation steps:

- **Make `grader/voice/score.py` and `grader/audio.py` fail-closed**:
  - Require `metadata.json` to exist and contain explicit `scenario`,
    `uplink_asset_id`, `downlink_asset_id`, and `burst_origin_ms` (plus
    `rir_asset_id`, `acoustic_delay_ms`, `far_lead_ms`, `enr_db`,
    `render_tap is True` for `aec`, and `rebind_ms` for `nat-rebind`).
  - Require `timestamps.json`, `downlink.wav`, and `downlink_timestamps.json`
    to exist in `grade()`; remove the `if path is None` silent zero-latency
    clock fallback from `_clock()` (moving any synthetic uniform-clock helper
    for unit tests into `grader/test_voice.py` or an explicit test helper).
  - Require `word_timestamps_ms` in `corpus` during `_rebind_scores()` instead
    of fabricating uniformly spaced word times, and canonicalize on `rebind_ms`
    (dropping `ip_rebind_ms` from `runner/voice/run.py` and
    `grader/voice/score.py`).
  - Require explicit `pilot_seed`, `pilot_amplitude`, and `pilot_chip_rate_hz`
    in `corpus.json` for `grader/voice/score.py:grade()` (raising `ValueError`
    when `corpus.json` omits pilot config rather than silently falling back to
    Epoch 1 defaults; update `adapters/voice_live.py` and
    `adapters/voice-moq-native/test_live.py` to write pilot metadata into their
    synthetic `corpus.json`).
  - In `grader/voice/report.py:validate()`, require both `uplink` and `downlink`
    sections for current schema versions (`>= 19`) while preserving read
    compatibility with retained legacy test fixtures if needed.
- **Make A/V `grader/stamp.py:stamp()` atomic**:
  - Stage `video.y4m` and `audio.wav` (for both single-duration and
    `--durations` modes) into a sibling temporary directory under
    `output.parent` and atomically rename into `output` only after `ffmpeg`
    exits 0 and every frame/sample count is verified, refusing an existing
    non-empty `output` (matching `stamp_voice()`).
- **Add `profiles/LOCK.json` and epoch-immutability / cross-repo consistency
  tests**:
  - Create `profiles/LOCK.json` recording exact SHA-256 digests of every
    actually published immutable epoch file
    (`profiles/voice-epoch-1/policy.toml`, `profiles/voice-epoch-3/policy.toml`,
    and `profiles/epoch-1/{policy,scenarios}.toml` once A/V Epoch 1 publishes —
    omitting unpublished `profiles/voice-epoch-2/policy.toml`), and mark
    `published = false` on `[epochs.2]` in `profiles/voice/epochs.toml` so
    the lock check deterministically distinguishes published vs
    retired-unpublished epochs.
  - Add a PR-tier test (covered by `quest.toml` on `profiles/**`, `grader/**`,
    `site/src/lib/data.ts`) verifying:
    - Every file listed in `profiles/LOCK.json` matches its recorded SHA-256.
    - Every published epoch in `profiles/voice/epochs.toml` (`<= active`,
      excluding `published = false`) and `profiles/epoch-1/` is present in
      `profiles/LOCK.json`.
    - Active epoch and `schema_version` agree across `profiles/voice/epochs.toml`,
      `profiles/epoch-1/`, `grader/`, and `site/src/lib/data.ts`'s `KNOWN`.
- **Validation**:
  - Update existing tests in `grader/test_voice.py`, `grader/test_golden.py`,
    `runner/test_voice.py`, and `adapters/voice_live.py` to supply explicit
    metadata/timestamps/pilot config rather than relying on silent defaults.
  - Add negative tests verifying missing `metadata.json`, `timestamps.json`,
    `downlink.wav`, `burst_origin_ms`, `aec` `far_lead_ms`/`acoustic_delay_ms`/
    `enr_db`, `word_timestamps_ms`, and `corpus.json` pilot parameters all raise
    `ValueError`, verifying interrupted `stamp()` leaves no partial output, and
    verifying mutating a locked historical epoch file fails the lock test.
  - Run `just check` and `just ci`.

## Required

- [Publish the first A/V run and launch bench.moq.dev](/quest/m1/site-and-schedule.md) - freezes A/V stamper/policy edits until launch and lets `profiles/LOCK.json` lock `profiles/epoch-1/` in the same PR

## Hosts

- linux - Voice/A/V grader, stamper, and profile-lock tests run on Linux

## Related

- [Voice Epoch 4: fix timing pilot collision and month abbreviations](/quest/m3/voice-epoch-4-pilot-and-normalizer.md) - relies on explicit pilot metadata from `corpus.json` so Epoch 4 never falls back to Epoch 1's 8-sample pilot
- [Voice Epoch 4: shipped-stack nat-rebind non-recovery with live netem coverage](/quest/m3/voice-epoch-4-nat-rebind.md) - defines the persisted non-recovery evidence contract for empty `downlink.wav`
