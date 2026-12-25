# m3: simplify adapters, runner, and site, and expand post-launch epochs

## Goal

Consolidate duplicated browser/WebRTC adapter infrastructure, shared runner and
publisher primitives, premature site code, and redundant Voice toolchains — and
prepare post-launch epoch-2 benchmark suites (such as harder conferencing AEC
stress rooms) — so `moq-dev/bench` stays lean, fast to test, and easy to extend
across future epochs without weakening any `AGENTS.md` Anti-Tamper rule or
blocking the `2027-01-05` launches.

## Plan

Every quest in `m3` preserves published epoch-1 evidence schemas and keeps
genuinely useful test, calibration, visual, and local-preview capabilities
intact while deleting real duplication and unnecessary toolchains. Quests run
independently in parallel unless an upstream `moq-dev/moq` dependency gates
retirement.
