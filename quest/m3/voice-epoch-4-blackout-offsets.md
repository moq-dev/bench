# [S] Voice Epoch 4: deterministic per-seed blackout offsets

## Goal

Eliminate TCP RTO phase-locking across seeds in staged Voice Epoch 4
([moq-dev/bench#249](https://github.com/moq-dev/bench/issues/249)) by shifting
uplink and downlink blackout start times deterministically per seed in
`profiles/voice-epoch-4/policy.toml`, verifying kernel steps against the policy
(never on-disk `profile.toml`), keeping active Voice Epoch 3 copy and profiles
untouched, and fixing the site timeline seed-switch cache race.

## Plan

Decided 2026-12-29 (maintainer, `/quest-plan` 24-hour PR audit):

- ✅ Split `#249` per-seed blackout offsets out of the reverted `#278`
  megaprint into an isolated `[S]` quest touching zero adapter media code,
  strictly gating all copy and schedule changes on Epoch 4 so active Epoch 3
  stays immutable (`AGENTS.md` Rule 6).

Implementation steps:

- **Stage deterministic seed offsets in `profiles/voice-epoch-4/policy.toml`**:
  - Declare `uplink_blackout_start_offsets_ms = [0, 150, 350]` and
    `tts_blackout_after_ttfa_offsets_ms = [-150, 0, 100]` (matching the
    measured safe offsets that keep every seed's `unsent_share >= 0.5` on
    existing `tts-blackout-*` scenarios and break TCP's 200 ms RTO rhythm).
  - Apply seed offsets in `runner/voice/matrix.py` (`VoiceCell.profile_text`)
    only when the active/selected epoch's policy declares the offset list,
    leaving Epochs 1–3 bit-identical.
- **Verify impairment steps against policy, not adapter-adjacent disk state**:
  - In `runner/voice/impairment.py`, compute expected step timing directly from
    `scenario_policy(profile)` + `seed` (using the offset list from the
    selected epoch's policy) rather than trusting an existing `profile.toml` on
    disk during `record()` or `verify_impairment()`.
- **Epoch-gate `publish/voice.py` copy & expose per-seed schedules cleanly**:
  - In `publish/voice.py:scenario()`, keep `"starting half a second in."` for
    epochs without `tts_blackout_after_ttfa_offsets_ms` (Epochs 1–3) and emit
    the seed-offset description + `seed_links` / `seed_start_offsets_ms` /
    `seed_after_ttfa_offsets_ms` only when offsets are configured.
  - In `site/src/lib/voice/run.ts:conditions()`, display the actual seed offset
    range (e.g., `0.35–0.6 s`) instead of showing only Seed 1's shifted offset
    as if all three seeds fired at the same instant.
  - In `site/src/components/voice/Delay.astro` and `site/src/scripts/delay.ts`
    (plus `scrubber.ts`), pass `seed` explicitly into `read()` rather than
    reading `document.querySelector("input[name=seed]:checked")` after an
    `await`, preventing fast seed switches from permanently binding the wrong
    seed's blackout bands into the memoized cache.
- **Validation**:
  - Add unit tests in `runner/test_voice.py`, `publish/test_publish.py`, and
    `site/test/voice.test.ts` proving:
    - Epoch 3 profiles, `publish/voice.py` scenario text, and `runner/fixtures/tc.json`
      remain unchanged.
    - Epoch 4 seeds 1–3 generate distinct blackout timestamps, `verify_impairment`
      rejects tampered step times even if `profile.toml` is edited, and `delay.ts`
      binds bands to the requested seed independent of DOM selection changes.
  - Run `just check` and `just ci`.

## Required

- [Revert PR #278 to restore clean Voice Epoch 3 and unblock Epoch 4](/quest/m3/revert-voice-epoch-4-rebind-and-clocks.md) - reverts `#278`'s conflicting offset edits first

## Hosts

- linux - Voice runner, publisher, and site tests run on Linux

## Closes

- [moq-dev/bench#249](https://github.com/moq-dev/bench/issues/249)

## Related

- [Voice Epoch 4: reply-dropout added-delay metric and start/mid/end latency sweep](/quest/m3/voice-epoch-4-reply-dropouts.md) - builds on Epoch 4's per-seed downlink offset machinery
- [Verify and cut over to Voice Epoch 4](/quest/m3/verify-voice-epoch-4.md) - rehearses and cuts over staged Voice Epoch 4
