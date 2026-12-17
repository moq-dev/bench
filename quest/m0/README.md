# m0: benchmark harness, grader, and v1 adapters

## Goal

Build the open-source black-box media stamper & perceptual grader (VMAF, ViSQOL
v3, glass-to-glass latency, freezes, lip sync, side-by-side MP4s), the
anti-tamper dual 1:1 `moq-shaper` orchestrator, and all 9 v1 adapters (4 MoQ +
5 WebRTC) using H.264 + Opus and each stack's own built-in adaptation.

## Plan

Every quest in `m0` enforces the anti-tamper invariants in `AGENTS.md`
(uniform black-box media boundary, verified `moq-shaper --report`/`verify` +
byte floor, runtime-observed `adapter.json`, Clean baseline sanity gate, 3
fixed seeds with exclusive host lock, and coverage-paired metrics).
