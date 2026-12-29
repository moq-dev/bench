# [S] Voice Epoch 4: add deterministic per-seed blackout offsets

## Goal

Eliminate TCP RTO backoff phase-locking across seeds (`#249`) in staged Voice
Epoch 4 (`profiles/voice-epoch-4/`) by applying identical deterministic
per-seed timing offsets to uplink and downlink blackout scenarios across every
adapter—preserving `unsent_share >= 0.5` on every seed and keeping active Voice
Epoch 3 untouched until cutover.

## Plan

Decided 2026-12-28 (maintainer, `/quest-plan` in PR `#258`; split from
`voice-epoch-4-rebind-and-clocks.md` during `/quest-plan` parallel-unblocking
audit):

- ✅ Deterministically offset blackout timing per seed in staged Voice Epoch 4
  (`#249`) using identical per-seed offsets across every adapter without
  multiplying matrix size: `start_ms` offsets `[0, +150, +350]` ms for uplink
  blackouts, and `after_ttfa_ms` offsets `[-150, 0, +100]` ms (350 / 500 /
  600 ms) for downlink `tts-blackout-*` so 6× TTS synthesis still leaves
  ~74% / 63% / 56% of the 8.09 s reply unsent when the blackout begins—safely
  above the `unsent_share >= 0.5` anti-bypass gate (rejected: apply `+350` ms
  to downlink `tts-blackout-*`, which leaves only ~37% unsent and voids the
  run; add a multi-length sweep; keep fixed timing).
- ✅ Split `#249` (pure Python/TOML/TS, zero adapter changes) out of the former
  combined `voice-epoch-4-rebind-and-clocks.md` quest so it lands in parallel
  with `#248` (`nat-rebind`) and agent-clock centralization once
  `/quest/m3/voice-metric-registry.md` merges (rejected: keep three orthogonal
  changes serialized inside one 157-line quest).

Implementation steps:

- **Stage `profiles/voice-epoch-4/policy.toml` if not yet created by a sibling
  Epoch 4 quest**:
  - If `profiles/voice-epoch-4/policy.toml` and `staged = 4` (`[epochs.4]`,
    `schema_version = 21`) in `profiles/voice/epochs.toml` are not yet on
    `main`, copy `profiles/voice-epoch-3/policy.toml` with `epoch = 4` and
    register `staged = 4` (leaving `active = 3` and `profiles/voice-epoch-3/`
    untouched until [Verify and cut over to Voice Epoch 4](/quest/m3/verify-voice-epoch-4.md)).
- **Add deterministic per-seed blackout offsets (`#249`)**:
  - In staged `profiles/voice-epoch-4/policy.toml` and `runner/voice/matrix.py`
    (`_steps` / `VoiceCell.profile_text(seed)`):
    - Apply locked per-seed `start_ms` offsets (`[0, 150, 350]` ms) to uplink
      blackout scenarios (`blackout-*`) for Voice Epoch 4 while keeping active
      Voice Epoch 3 (`--epoch 3`) fixed.
    - Apply locked per-seed `after_ttfa_ms` offsets (`[-150, 0, 100]` ms,
      yielding 350 / 500 / 600 ms) to downlink blackout scenarios
      (`tts-blackout-*`) so `unsent_share >= 0.5` remains comfortably satisfied
      for 6× TTS synthesis on all three seeds.
  - Verify each seed's shifted step schedule in `runner/voice/impairment.py`
    and update `publish/voice.py` and `site/` so per-seed blackout offsets are
    rendered accurately rather than assuming one `start_ms`/`after_ttfa_ms`
    across all seeds (preserving rendering of retained Voice Epochs 1–3).
- **Validation**:
  - Add unit and netem tests in `runner/test_voice.py`,
    `runner/test_voice_netem.py`, `publish/test_publish.py`, and `site/test/`
    covering uplink `start_ms` and downlink `after_ttfa_ms` per-seed offsets
    (including `unsent_share >= 0.5` on all 3 seeds), per-seed site/report
    rendering, and unchanged active Voice Epoch 3 behavior.
  - Run `just check` and `just ci`.

## Required

- [Replace scattered Voice metric and epoch definitions with a single declarative registry](/quest/m3/voice-metric-registry.md) - provides the staged Voice Epoch 4 registry and `--epoch` selector

## Hosts

- linux - two-netns netem Voice blackout offset verification runs on Linux

## Closes

- [moq-dev/bench#249](https://github.com/moq-dev/bench/issues/249)

## Related

- [Verify and cut over to Voice Epoch 4](/quest/m3/verify-voice-epoch-4.md) - rehearses and cuts over all staged Voice Epoch 4 changes together
- [Voice Epoch 4: enforce shipped-only nat-rebind and score non-recovery](/quest/m3/voice-epoch-4-nat-rebind.md) - sibling Voice Epoch 4 quest
- [Voice Epoch 4: centralize agent-side uplink arrival and playout clocks](/quest/m3/voice-epoch-4-agent-clocks.md) - sibling Voice Epoch 4 quest
