# m1: public index site (bench.moq.dev) and monthly schedule

## Goal

Deploy the public interactive Media Transports Benchmark index at
`bench.moq.dev` directly from `moq-dev/bench`, backed by R2 immutable artifacts
and a monthly + on-demand `azure-x64` scheduled run, and link it from `moq.dev`.

## Plan

The site and its pipeline build against local runs while `m0` finishes. The
launch waits for all 9 verified v1 adapters and for Chrome 160 to be stable.
