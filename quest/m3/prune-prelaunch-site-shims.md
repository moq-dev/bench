# [XS] Prune pre-launch schema shims and unused Voice catalog entries

## Goal

Delete dead pre-launch backwards-compatibility shims in `site/src/lib/data.ts`
for schema versions that have zero published runs (`av` 10–12, `voice` 15–17),
and remove unused `barge-in` catalog declarations from `publish/voice.json` and
`site/src/lib/voice/run.ts` while keeping `grader/voice/` barge-in scoring and
`voice-calibrate` intact.

## Plan

Decided 2026-12-27 (maintainer, `/quest-plan`):

- ✅ Prune dead pre-launch site schema shims and orphan catalog entries as part
  of pre-launch cleanup (rejected: retain migration code for unpublished
  pre-launch schemas). Zero runs exist in R2 on any pre-launch schema, so
  maintaining multi-version backfill code adds pure complexity.

Implementation steps:

1. **Delete nonexistent-run shims in `site/src/lib/data.ts`:** restrict `KNOWN`
   to the single current Epoch 1 schema version for `av` and `voice`, delete
   `V10_AV_UNAVAILABLE`, `V12_AV_UNAVAILABLE`, `V13_AV_UNAVAILABLE`,
   `V15_TRAILING`, `voiceSchema15`, and any remaining older-schema backfill
   branches, and remove their shim-only test loops in `site/test/data.test.ts`
   while keeping strict unknown-schema rejection tests.
2. **Drop unused `barge-in` catalog entries from `publish/voice.json` and
   `site/src/lib/voice/run.ts`:** remove `groups.barge-in` and the four unused
   `barge-in`-only metrics (`downlink.barge_in_stop_ms`,
   `downlink.barge_in_post_stop_leak_ms`, `downlink.post_interrupt_wire_bytes`,
   `downlink.post_interrupt_tail_wire_bytes`) until a real `barge-in` epoch
   lands. Keep `aec.false_barge_in_rate_pct` (used by `aec`) and leave
   `grader/voice/` barge-in scoring and `grader/voice/calibrate.py` untouched.
3. Update `site/test/` and `publish/test_publish.py` assertions as needed, and
   run `just site`, `just check`, and `just ci`.

## Related

- [Trim Epoch 1 A/V workloads and Voice uplink-blackout grid before lock](/quest/m0/trim-epoch-1-matrices.md) - bumps the active Epoch 1 schema versions
- [Allow bounded, logged capture reruns strictly for ContendedHost voids](/quest/m0/bounded-contention-retries.md) - updates `run.json` schema acceptance
- [Publish the first A/V run and launch bench.moq.dev](/quest/m1/site-and-schedule.md) - first public run locks the real schema baseline
- [Publish the first Voice run on bench.moq.dev/voice](/quest/m2/voice-site-and-schedule.md) - first public Voice run locks the real schema baseline
