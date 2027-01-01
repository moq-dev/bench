# [M] Add track-swap barge-in (STFU) scenarios in staged Voice Epoch 6

## Goal

Add deterministic caller barge-in (`STFU`) scenarios in staged Voice Epoch 6
(`profiles/voice-epoch-6/`) once upstream `moq-dev/moq` ships track-swap /
reply-cancellation semantics (`VISION.md` North-Star Bet #2), measuring how
fast each stack silences stale agent TTS audio and begins playing the new
post-interruption reply across MoQ (track swap / cancel old track), WebRTC
(track mute/replace), and WebSocket TCP (queued TCP stream flush vs. drop)
under clean and impaired links.

## Plan

Decided 2027-01-01 (maintainer, `/quest-plan` vision backlog audit):

- ✅ Re-introduce barge-in cleanly in staged Voice Epoch 6 (`m11`) behind an
  explicit upstream wait once stock `moq` CLI and `@moq/watch` expose public
  track-swap cancellation (`STFU`), rather than building bespoke adapter flush
  hacks (which were intentionally pruned earlier in `m3` per `AGENTS.md` Rule
  8).
- ✅ Keep barge-in scenarios focused on 2 orthogonal conditions (clean link +
  congested/bufferbloated downlink where TCP in-flight TTS buffers and MoQ's
  6× TTS burst make stale-audio cancellation stark), paired with objective
  completeness/interruption and WER metrics (`AGENTS.md` Rules 6–7).

Implementation steps:

- **Define `barge-in` call mode and grader formulas (`profiles/voice-epoch-6/`,
  `grader/voice/`)**:
  - Extend the Voice adapter contract with `--call-mode barge-in`: the agent
    begins synthesizing reply 1 (`tts_speed = 6`), the caller interrupts at a
    deterministic runner-stamped offset (`barge_in_ms`), and the agent cancels
    reply 1 and immediately synthesizes reply 2 using only each stack's stock
    cancellation API (MoQ track finish/swap, WebRTC track stop/replace, WS
    message-boundary stop without closing the TCP socket).
  - Grade three objective timing & completeness metrics in
    `grader/voice/score.py` (declared in `profiles/voice/schema.toml` with
    Epoch 6 `since_schema`):
    - `barge_in.stale_audio_ms` (how much stale reply-1 audio plays at the
      caller speaker after the agent received the interruption trigger),
    - `barge_in.reply2_ttfa_ms` (time from interruption trigger until reply-2
      speech starts playing at the caller speaker),
    - paired with reply-2 `speech_coverage_pct`, `silence_pct`, and uplink
      interruption `wer` / `entity_accuracy_pct` (`AGENTS.md` Rule 6).
- **Wire Voice adapters, runner, publisher, and site (`adapters/voice-*`,
  `runner/voice/`, `publish/`, `site/`)**:
  - Wire stock cancellation across all 10 Voice rows with zero bespoke jitter
    buffers or custom packet droppers (`AGENTS.md` Rules 1 & 8).
  - Add randomized ground-truth oracle tests in `grader/test_voice_oracles.py`
    for `barge_in.stale_audio_ms` and `barge_in.reply2_ttfa_ms`, plus live
    Linux netem tests across `moq-js`, `moq-native`, `webrtc-chrome`,
    `webrtc-livekit`, `webrtc-pion`, and `ws-opus`/`ws-pcm16`.
  - Render barge-in lanes and paired `conversation.wav` / `reply.wav` waveforms
    on `/voice/` while keeping published Voice Epochs 1–5 immutable.
- Run `just check` and `just ci`.

## Waiting

- moq-dev/moq: wait until upstream MoQ track-swap / barge-in reply cancellation (`STFU`) is shipped in `@moq/publish`, `@moq/watch`, and stock `moq` CLI on `moq-dev/moq` `main`. Check: shipped `moq` CLI and `@moq/watch` expose public track cancellation/replacement that drops queued stale reply audio immediately without adapter workarounds (bumping `flake.lock` is this quest's first implementation step).

## Required

- [Verify and cut over to Voice Epoch 5](/quest/m6/verify-voice-epoch-5.md) - Voice Epoch 5 cuts over before Epoch 6 is staged

## Hosts

- linux - live two-netns netem Voice barge-in tests run on Linux

## Related

- [Expand Voice corpus to deterministic multi-speaker and multi-accent set](/quest/m11/voice-multi-speaker-corpus.md) - sibling staged Voice Epoch 6 upgrade
- [Enable MoQ browser Wasm AEC in staged Voice Epoch 6](/quest/m11/voice-moq-browser-wasm-aec.md) - sibling staged Voice Epoch 6 upgrade
