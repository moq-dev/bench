# m7: continuous upstream feedback and regression bisection

## Goal

Turn `moq-dev/bench` from a monthly scoreboard into an automated, continuous
feedback loop for `moq-dev/moq`, `web-transport`, and `kodecs` (`VISION.md`
Scale Pillar #2): run scheduled nightly `just quick` checks against upstream
`moq` `main` beside the pinned baseline without touching immutable R2 `runs/`,
and provide a one-command deterministic `git bisect` wrapper over `just quick`
to pinpoint upstream regressions cleanly.

## Plan

Every quest in `m7` keeps scheduled upstream tracking isolated from monthly
immutable publications (`release/bench` and `bench.yml`), runs secret-free on
the dedicated benchmark host without cancelling in-flight monthly sweeps,
enforces full netem and Clean capture gates, and preserves paired reporting
(`AGENTS.md` Rules 2–7).
