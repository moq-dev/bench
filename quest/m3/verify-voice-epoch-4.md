# [S] Verify and cut over to Voice Epoch 4

## Goal

Rehearse the complete staged Voice Epoch 4 matrix (`#248`–`#252`, harness-owned
arrival/playout clocks, unified browser AEC room, incommensurate pilot, and
per-seed blackout offsets) end-to-end on Linux, verify backward compatibility
with retained Voice Epochs 1–3 on `bench.moq.dev`, and flip the active Voice
default to Epoch 4 once PR `#257` (Voice Epoch 3) has landed.

## Plan

Decided 2026-12-28 (maintainer, `/quest-plan`):

- ✅ Let draft PR `#257` land as Voice Epoch 3 and cut over all batched
  `#248`–`#252` fixes together as **Voice Epoch 4** in one verified cutover
  quest so we pay only one full `nixos` Voice rehearsal and publication sweep
  (rejected: cut over per issue across Epochs 4–8).

Implementation steps:

- Confirm draft PR `#257` (Voice Epoch 3, `uplink.speech_arrived_ms`) has
  landed on `main` (and its Epoch 3 schema is registered in
  `profiles/voice/epochs.toml` and `profiles/voice/schema.toml`).
- Run a live Linux `tc netem` rehearsal across the staged Voice Epoch 4 matrix
  via `--epoch 4` and verify:
  - Every Clean seed passes objective capture integrity gates (`AGENTS.md` Rule
    4) AND scores `buzz_ms == 0` on clean rows (`#251`).
  - `nat-rebind` logs stack-observed detection-to-recovery timing with zero
    adapter-authored netlink/interface watchers (`#248`).
  - `blackout-*` and `tts-blackout-*` verify shifted per-seed `start_ms`
    schedules across all 3 seeds without phase-locking TCP RTO (`#249`).
  - `aec` runs all browser rows through `adapters/chromium/room.py` with full
    `capture_settings` and separates working AEC3 rows from the uncancelled
    MoQ JS baseline (`#250`).
  - Month abbreviations (`Aug` / `August`) normalize cleanly (`#252`).
- Build the site locally with retained Voice Epochs 1–3 alongside the staged
  Voice Epoch 4 bundle and verify every page, chart, audio player, and
  `publish report` output renders cleanly.
- Flip `active = 4` in `profiles/voice/epochs.toml` (leaving Epochs 1–3
  immutable per `AGENTS.md` Rule 6), update `runner/README.md`,
  `grader/README.md`, and `publish/README.md`, and immediately dispatch
  `.github/workflows/bench.yml` (`rehearse` on `voice`) after merge to confirm
  a clean `nixos` full-matrix run before the next monthly cron.
- Run `just check` and `just ci`.

## Required

- [Voice Epoch 4: fix timing pilot collision and month abbreviations](/quest/m3/voice-epoch-4-pilot-and-normalizer.md) - pilot and normalizer fixes must land before Epoch 4 rehearsal
- [Voice Epoch 4: enforce shipped-only nat-rebind, per-seed blackout offsets, and harness-owned clocks](/quest/m3/voice-epoch-4-rebind-and-clocks.md) - `nat-rebind`, per-seed blackout offsets, and centralized clocks must land before rehearsal
- [Voice Epoch 4: unify browser AEC room and recalibrate echo scenario](/quest/m3/voice-epoch-4-aec-room.md) - unified AEC room and `#250` calibration must land before rehearsal

## Hosts

- linux - full Voice Epoch 4 two-netns netem rehearsal runs on Linux

## Related

- [Replace scattered Voice metric and epoch definitions with a single declarative registry](/quest/m3/voice-metric-registry.md) - registry driving Voice Epoch 4
- [moq-dev/bench#248](https://github.com/moq-dev/bench/issues/248) - `nat-rebind` fairness
- [moq-dev/bench#249](https://github.com/moq-dev/bench/issues/249) - per-seed blackout phase offsets
- [moq-dev/bench#250](https://github.com/moq-dev/bench/issues/250) - unified AEC room & calibration
- [moq-dev/bench#251](https://github.com/moq-dev/bench/issues/251) - pilot vs. `buzz_ms`
- [moq-dev/bench#252](https://github.com/moq-dev/bench/issues/252) - month abbreviations
