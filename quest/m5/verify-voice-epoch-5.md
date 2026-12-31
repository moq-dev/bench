# [S] Verify and cut over to Voice Epoch 5

## Goal

Rehearse the complete staged Voice Epoch 5 matrix (`--epoch 5`, including
`caller-bloat` and `tts-bloat` across all 10 contenders) end-to-end on Linux
and `nixos`, verify backward compatibility with retained Voice Epochs 1–4 on
`bench.moq.dev/voice`, and cut the active Voice default over to Epoch 5 safely
(`active = 5` in `profiles/voice/epochs.toml`).

## Plan

Decided 2026-12-29 (maintainer, `/quest-plan`):

- ✅ Give Voice Epoch 5 its own dedicated verification and cutover quest after
  [Stage Voice Epoch 5 competing-TCP bufferbloat scenarios](/quest/m5/voice-epoch-5-bufferbloat.md)
  lands so `active = 5` only flips after a complete green `nixos` rehearsal.

Implementation steps:

- **Rehearse the full staged Voice Epoch 5 matrix (`--epoch 5`)** on `nixos`
  via `.github/workflows/bench.yml` (`rehearse` on `voice` with `epoch = 5`)
  and verify:
  - Every Clean seed passes objective capture integrity gates (`AGENTS.md` Rule
    4) with zero regressions on existing blackout, `nat-rebind`, `cold-connect`,
    and `aec` scenarios.
  - Every `caller-bloat` (default, `-max-100`, `-max-5000`) and `tts-bloat`
    seed records positive competing-TCP `delivered_bytes`,
    `start_backlog_bytes >= min_start_backlog_ratio * queue_bytes` (at
    `utterance` / `first-audio`, calibrated below the observed Cubic trough)
    and `peak_backlog_bytes >= 0.8 * queue_bytes`, and passes media-only
    `>= 50%` anti-bypass byte floors (`AGENTS.md` Rule 2).
- **Verify site & report backward compatibility**:
  - Build `site/` locally with retained Voice Epochs 1–4 alongside the staged
    Voice Epoch 5 bundle and verify all pages, hard-drop vs. bufferbloat
    trade-off views, `conversation.wav` audio playback, and `publish report`
    outputs render cleanly (`AGENTS.md` Rules 6–7).
- **Cut over active default safely**:
  - Flip `active = 5` in `profiles/voice/epochs.toml` (keeping
    `profiles/voice-epoch-{1..4}/` immutable) and update `runner/README.md`,
    `grader/README.md`, and `publish/README.md` with the new bufferbloat
    scenarios.
  - After merge (well clear of the monthly `0 8 2 * *` cron window), dispatch
    `.github/workflows/bench.yml` (`rehearse` on `voice` with default inputs);
    revert the cutover commit immediately before the next cron if it fails.
    Once `rehearse` is green (following [Promoting a
    release](/publish/README.md#promoting-a-release)), confirm every
    cron-enabled suite (`av` and `voice`) has a green default `rehearse` on
    that exact `main` commit per the shared-ref promotion rule before
    fast-forwarding `release/bench` so the next scheduled Voice cron publishes
    Epoch 5 without releasing unrehearsed A/V code.
  - Run `just check` and `just ci`.

## Required

- [Stage Voice Epoch 5 competing-TCP bufferbloat scenarios](/quest/m5/voice-epoch-5-bufferbloat.md) - Epoch 5 scenarios, runner plumbing, and site views must land before rehearsal and cutover
- [Gate Voice Epoch 5 alignment, downlink grid, underruns, and AEC timeline fixes](/quest/m5/voice-epoch-5-grader-fixes.md) - Epoch 5+ grader formula and timeline fixes must land before Epoch 5 rehearsal and cutover
- [Fix Voice adapter Epoch 4 rebind/outage, AEC overlap, and room IPC bugs](/quest/m3/fix-voice-adapter-epoch4-and-room-ipc.md) - promised adapter and caller outage fixes must land before the Epoch 5 rehearsal exercises those paths

## Hosts

- linux - full Voice Epoch 5 two-netns netem rehearsal runs on Linux
