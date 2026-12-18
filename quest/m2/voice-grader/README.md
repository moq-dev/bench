# [XS] Verify all Voice AI graders end-to-end against pinned corpus

## Goal

Run end-to-end golden and negative verification of every `grader/voice/` scorer
(uplink WER, high-stakes entity accuracy, intelligible-turn %, end-of-turn
latency, downlink TTS-burst TTFA/underruns/silence %/ViSQOL v3, IP-rebind word
loss, barge-in speaker-silence stop latency, and synthetic-RIR double-talk AEC)
against the pinned real-human `corpus.moq.dev` bundle, confirming clean-pass
floors, byte-identical determinism on repeat runs, and playable side-by-side
conversation clips.

## Plan

Once all child quests in `quest/m2/voice-grader/` land, run `grader/voice-stamp`
against the pinned `corpus.moq.dev` bundle and drive both clean pass-through
and deterministic simulated impairments (blackout bursts over high-stakes
entities, mid-utterance IP-rebind drop, downlink TTS stall, delayed barge-in
stop, and uncancelled RIR echo) through `grader/voice/`. Verify:

- Clean pass-through clears all Voice AI Clean baseline floors (WER, 100%
  high-stakes entity accuracy, ViSQOL v3, ≥98% speech coverage) and produces
  deterministic reports across repeated invocations.
- Every simulated impairment degrades the paired raw metrics without hiding
  missing speech coverage.
- Generated `conversation.wav`, `comparison.mp4`, `transcript.json`, and
  `voice-timeline.jsonl` validate cleanly and play smoothly.

## Closes

- [moq-dev/bench#8](https://github.com/moq-dev/bench/issues/8)
