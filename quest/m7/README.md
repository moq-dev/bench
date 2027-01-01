# m7: continuous upstream feedback and regression bisection

## Goal

Turn `moq-dev/bench` from a periodic scoreboard into an automated, continuous
feedback loop for `moq-dev/moq`, `web-transport`, and `kodecs` (`VISION.md`
Scale Pillar #2): run scheduled Sun–Thu nightly `runner.quick` checks against
upstream `moq` `main` beside the pinned baseline inside a secret-free `quick`
job of `.github/workflows/bench.yml` without touching immutable R2 `runs/`, and
provide a one-command deterministic `git bisect` wrapper over single A/V and
Voice runner cells to pinpoint upstream `moq-dev/moq` regressions cleanly.

## Plan

Every quest in `m7` keeps scheduled upstream tracking isolated from
`release/bench` and the publishing jobs (`measure`, `upload`, `build`, `deploy`)
of `bench.yml`, preserves `concurrency: { group: bench, cancel-in-progress:
false, queue: max }` so nightly runs never displace weekly sweeps or release
rehearsals, enforces full netem and Clean capture gates, and preserves paired
reporting (`AGENTS.md` Rules 2–7).
