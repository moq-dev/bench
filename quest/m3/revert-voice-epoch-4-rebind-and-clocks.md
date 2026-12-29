# [S] Revert PR #278 to restore clean Voice Epoch 3 and unblock Epoch 4

## Goal

Cleanly revert [moq-dev/bench#278](https://github.com/moq-dev/bench/pull/278)
(`856e7ed7cd0ca956813eddada79056e8fd382526`) while preserving
[moq-dev/bench#280](https://github.com/moq-dev/bench/pull/280)'s teardown and
concurrency fixes in `adapters/voice-moq-js/`, restoring unregressed active
Voice Epoch 3 behavior, unblocking open PRs `#272`, `#276`, and `#279`, and
clearing the way to re-land Voice Epoch 4 rebind, blackout offsets, and shared
agent clocks as three focused, live-tested PRs.

## Plan

Decided 2026-12-29 (maintainer, `/quest-plan` 24-hour PR audit):

- ✅ Revert PR `#278` now and re-land its scope as three smaller, live-tested
  Voice Epoch 4 quests (`voice-epoch-4-blackout-offsets.md`,
  `voice-epoch-4-agent-clocks.md`, `voice-epoch-4-nat-rebind.md`) rather than
  patching `#278` in place (rejected: leave `#278` on `main` and repair its
  46-file surface incrementally). `#278` landed without a passing `just ci`
  (contention-aborted) and with zero live Epoch 4 `nat-rebind` tests, leaked 4
  regressions into active published Voice Epoch 3, crashes live on Epoch 4
  non-recovery in `voice-moq-js`/`voice-webrtc-livekit`/`voice-webrtc-chrome`,
  hardcodes `"decoder_backend": "moq-watch"` in `voice-moq-native` (violating
  `AGENTS.md` Rule 3), breaks `--resume`, erases `rebind_detected_ms` when
  `rebinds == 0`, and caused merge conflicts across `#272`, `#276`, and `#279`.

Implementation steps:

- Revert merge commit `856e7ed7cd0ca956813eddada79056e8fd382526` (`git revert
  -m 1 856e7ed7cd0ca956813eddada79056e8fd382526`) on top of current `main`:
  - Keep `AGENTS.md` accurate for active Voice Epoch 3 (restoring the pre-`#278`
    Epoch 3 description until Epoch 4 re-lands).
  - Keep `profiles/voice-epoch-4/policy.toml` staged from PR `#281` (reverting
    only the 6 lines `#278` added: `recovery_timeout_ms`,
    `uplink_blackout_start_offsets_ms`, `tts_blackout_after_ttfa_offsets_ms`).
  - Do **not** restore the deleted monolithic
    `quest/m3/voice-epoch-4-rebind-and-clocks.md` or overwrite the updated
    `quest/m3/` files added after `#278`.
- **Preserve and tighten PR `#280` in `adapters/voice-moq-js/`**:
  - Resolve the `adapters/voice-moq-js/agent.ts` revert conflict by keeping PR
    `#280`'s `finally` cleanup (`consumer`, `track`, `root`) and
    `adapters/voice-moq-js/test_live.py`'s `MAX_CAPTURE_CONCURRENCY = 4`.
  - Wrap each `.close()` call in `adapters/voice-moq-js/agent.ts`'s `finally`
    block so a throw from `consumer?.close()` cannot skip `track?.close()` or
    `root?.close()`.
- **Verify active Voice Epoch 3 restoration**:
  - Confirm `adapters/voice-webrtc-chrome/peer.js` restores the `+ TAIL_MS`
    post-utterance drain wait.
  - Confirm `publish/voice.py` and
    `site/src/pages/voice/[scenario]/[adapter].astro` no longer emit false
    `"Not recorded"` / `"Not detected"` rows or `"starting at the locked seed
    offset."` on Epoch 3.
  - Confirm `adapters/voice-websocket-tcp/caller.go` no longer swallows parent
    context cancellation on Epoch 3.
- **Validation**:
  - Run `just check` and full `just ci` on Linux (including live Voice suites)
    and confirm every suite passes cleanly.

## Hosts

- linux - Voice runner, adapter, and full `just ci` verification run on Linux

## Related

- [Voice Epoch 4: deterministic per-seed blackout offsets](/quest/m3/voice-epoch-4-blackout-offsets.md) - clean replacement for `#278`'s `#249` blackout offsets
- [Voice Epoch 4: shared harness agent clocks, speech_arrived_ms fix, and Clean sweep gate](/quest/m3/voice-epoch-4-agent-clocks.md) - clean replacement for `#278`'s shared-clock projection
- [Voice Epoch 4: shipped-stack nat-rebind non-recovery with live netem coverage](/quest/m3/voice-epoch-4-nat-rebind.md) - clean replacement for `#278`'s `#248` rebind handling
