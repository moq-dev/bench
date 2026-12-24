# [M] Add the bench.moq.dev run workflow

## Goal

One manually dispatched workflow measures the full A/V matrix, publishes it and
deploys the site, so that launching is one validated run.

## Plan

Decided 2026-12-17 (maintainer, `/quest-plan`): ✅ deploy `bench.moq.dev`
directly from `moq-dev/bench`, refreshed monthly + on-demand on `azure-x64`.

Decided 2026-12-24 (afk, `/quest-afk`, advisor ruling: split): the site and
publisher land first, and the run workflow stays in this quest. It uses write
tokens on a self-hosted runner, which only the maintainer can approve, while the
rest holds no secret. The host stays `azure-x64`, and measuring may move to
another machine by its runner label (alternative: hold the finished site until
that approval).

The site (`site/`), the publisher (`publish/`) and their tests landed in
[moq-dev/bench#92](https://github.com/moq-dev/bench/pull/92). A first draft of
the workflow and its test is in that PR's commit
[bb506d5](https://github.com/moq-dev/bench/commit/bb506d528e02a89b3249e325f06a43e77fdafe7a).

- **Workflow (`.github/workflows/bench.yml`):**
  - Monthly cron + `workflow_dispatch` on `azure-x64`, never on GitHub-hosted
    runners or pull requests. Leave the cron off until
    [launch](/quest/m1/site-and-schedule.md).
  - Runs the full A/V matrix under the exclusive benchmark lock, uploads it with
    `python3 -m publish`, then rebuilds and deploys the site.
  - Installs the mediasoup and LiveKit packages and builds Pion (Go) and str0m
    (Cargo) before measuring, since a capture has no route for downloads.
  - `GITHUB_TOKEN` is read-only, and write secrets live only in a
    protected-branch environment.
- **Isolation:** measuring runs npm, Go and Cargo dependencies of every
  contender, so treat that job as hostile to the jobs that hold tokens. Compare
  separate users, separate machines and a bundle hash passed between jobs, and
  give the maintainer the cost of each. Let measuring move to another machine by
  its runner label, since [a quiet host](https://github.com/moq-dev/bench/issues/94)
  may mean a rented one. `publish/run.py` describes the machine it runs on, so
  measuring elsewhere must hand that description over too.
- **Setup:** add the GitHub environment, secrets and runner access to
  [publish/README.md](/publish/README.md) and to the launch's `## Waiting`.
- **Verify:** lint with `actionlint` and `zizmor`, and hold the workflow to these
  rules with a test in the `site` suite.

## Related

- [moq-dev/bench#6](https://github.com/moq-dev/bench/issues/6) - parent site issue
- [moq-dev/bench#94](https://github.com/moq-dev/bench/issues/94) - a quiet host for measuring
