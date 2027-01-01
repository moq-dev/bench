# m11: Voice Epoch 6 — multi-speaker corpus, browser Wasm AEC, and barge-in

## Goal

Extend the Voice AI benchmark suite in staged Voice Epoch 6
(`profiles/voice-epoch-6/`) after Voice Epoch 5 cuts over (`VISION.md`
North-Star Bets #2, #4, & #6): expand beyond one English speaker to a
deterministic multi-speaker/accent corpus, evaluate MoQ's browser Wasm AEC
(`moq-dev/moq#14139`) head-to-head against Chrome AEC3 and LiveKit on the
unified echo room, and add track-swap barge-in (`STFU`) interruption tests.

## Plan

Every quest in `m11` keeps published Voice Epochs 1–5 immutable (`AGENTS.md`
Rule 6), enforces offline deterministic grading with cross-architecture
calibration (`grader/voice-calibrate --verify`), and avoids bespoke adapter DSP
or reconnect hacks (`AGENTS.md` Rules 1 & 8).
[Expand Voice corpus to deterministic multi-speaker and multi-accent set](/quest/m11/voice-multi-speaker-corpus.md)
owns creating the staged `profiles/voice-epoch-6/` scaffold (`staged = 6` in
`profiles/voice/epochs.toml`). A dedicated `verify-voice-epoch-6.md` rehearsal,
`profiles/LOCK.json` update, and `active = 6` cutover quest will be planned
once the staged Epoch 6 implementation quests near completion.
