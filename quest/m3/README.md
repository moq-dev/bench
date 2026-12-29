# m3: simplify adapters, runner, and site

## Goal

Consolidate duplicated browser/WebRTC adapter infrastructure, shared runner and
publisher primitives, premature site code, and redundant Voice toolchains so
`moq-dev/bench` stays lean, fast to test, and easy to extend across future
epochs without weakening any `AGENTS.md` Anti-Tamper rule or blocking the Epoch 1
launches.

## Plan

Every quest in `m3` preserves published epoch-1 evidence schemas and keeps
genuinely useful test, calibration, visual, and local-preview capabilities
intact while deleting real duplication and unnecessary toolchains. Quests run
independently in parallel unless gated on
[Publish the first A/V run and launch bench.moq.dev](/quest/m1/site-and-schedule.md)
(to keep the A/V launch path frozen until Epoch 1 publishes) or an upstream
`moq-dev/moq` dependency.
