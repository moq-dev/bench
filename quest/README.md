# moq-dev/bench questline

## Goal

Organize `moq-dev/bench` work into ordered milestones so the black-box media
stamper/grader, dual 1:1 Linux `tc netem` orchestrator, MoQ & WebRTC adapters,
public `bench.moq.dev` index, and Voice AI shootout (`bench.moq.dev/voice`) can
be built and verified in parallel without weakening benchmark integrity.

## Plan

- [m0](/quest/m0/README.md): core black-box media stamper & perceptual grader,
  anti-tamper dual 1:1 orchestrator, and all v1 MoQ and WebRTC adapters.
- [m1](/quest/m1/README.md): public interactive index site (`bench.moq.dev`),
  R2 artifact publishing, and monthly scheduled runs.
- [m2](/quest/m2/README.md): Voice AI black-box corpus & offline ASR/TTS/AEC
  graders, self-contained contender harness staged across `moq` `0.22.x`/`0.23`/
  `0.24` epochs, and the `bench.moq.dev/voice` shootout view.
- [m3](/quest/m3/README.md): simplify adapters, runner, publisher, and site
  without breaking published epoch-1 schemas or weakening anti-tamper rules.
