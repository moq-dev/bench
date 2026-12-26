# [S] Parallelize and isolate live netns test suites

## Goal

Cut uncached `just ci` wall time 2.5x–3x and eliminate self-contention between
real-time browser/netns suites and builds by bounding concurrent live browser
calls across processes, parallelizing sequential captures in `moq-native` and
`voice-netem`, trimming redundant unscored uplink durations, and preserving the
repository's install-script safety check.

## Plan

- ✅ Move `moq-native` and `voice-netem` into the fast phase, keep `voice-netem`
  outside the shared browser slot pool, and count the mediasoup build capture in
  the four-slot pool.
- ✅ Parallelize independent netns and native captures while retaining the live
  netem and capture integrity assertions.
- ✅ Trim redundant unscored Voice work and restore direct `npm ci`/`bun install`
  commands after the advisor found the install stamp did not detect manual
  `node_modules` drift.
- ✅ Verify with `just check`, `just ci`, and uncached PR-versus-`origin/main`
  measurements.

## Waiting

- Maintainer: Decide whether to add a lockfile-only install stamp after the
  advisor found that it misses manual `node_modules` drift. The current direct
  installers are safe and preserve the base install-script test. The later Nix
  bundling quest can remove these installs entirely.

## Hosts

- linux - live netns and Chromium tests run on Linux

## Related

- [Scope quest.toml cache paths and move MoQ JS bundles to adapter builds](/quest/m0/scope-quest-test-cache-and-bundles.md) - prevents unrelated commits from running these suites at all
- [Bundle LiveKit and mediasoup JS dependencies in Nix](/quest/m1/nix-bundle-sfu-js.md) - later replaces the LiveKit and mediasoup install steps with Nix fixed-output `node_modules` while `site` keeps its direct lockfile install
- [Lengthen live Voice synthetic replies and keep 1,000 ms step margin](/quest/m0/voice-live-impairment-margin.md) - coordinates live Voice synthetic clip lengths
- [moq-dev/bench#163](https://github.com/moq-dev/bench/issues/163) - busy-host impairment failures in live Voice suites
