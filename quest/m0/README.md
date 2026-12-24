# m0: benchmark harness, grader, and v1 adapters

## Goal

Build the open-source black-box media stamper & perceptual grader (VMAF, ViSQOL
v3, glass-to-glass latency, freezes, lip sync, first-class startup metrics,
uniform post-warmup steady-state window, side-by-side MP4s), the anti-tamper
dual 1:1 Linux two-netns `veth` + `tc netem` orchestrator, and all 11 v1
adapters (4 MoQ + 7 WebRTC) using H.264 + Opus and each stack's own built-in
adaptation.

## Plan

Every quest in `m0` enforces the anti-tamper invariants in `AGENTS.md`
(uniform black-box media boundary, unprivileged Linux two-netns `veth` +
`tc netem` `impairment.report.json` + byte floor, runtime-observed
`adapter.json` including negotiated simulcast/ABR ladder verification, uniform
warmup prefix + steady-state Clean sanity gate + first-class startup metrics,
3 fixed deterministic seeds with exclusive host lock, and coverage-paired metrics).
