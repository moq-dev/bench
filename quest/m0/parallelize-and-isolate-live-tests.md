# [S] Parallelize and isolate live netns test suites

## Goal

Cut uncached `just ci` wall time 2.5x–3x and eliminate self-contention between
real-time browser/netns suites and builds by bounding concurrent live browser
calls across processes, parallelizing sequential captures in `moq-native` and
`voice-netem`, trimming redundant unscored uplink durations, and guarding
`npm ci`/`bun install` behind lockfile hashes.

## Plan

Implementation steps:

1. **Prevent live suite self-contention without disabling task caching**:
   - Keep `cache = true` intact across `quest.toml` (never chain cached test
     tasks with `after`, which disables caching on the upstream task).
   - Move `moq-native` into `phase = "fast"` alongside the other real-time
     browser/netns suites so it no longer runs beside `cargo test`, `npm ci`, or
     `site` builds.
   - Add a lightweight cross-process slot lock (bounded pool of `flock` slot
     files under a fixed host-wide path `/tmp/moq-bench-live-slots` matching
     `runner/host.py`'s `/tmp/moq-bench.lock` and using the multi-user-safe
     `fs.protected_regular=2` open pattern — `O_RDONLY | O_NOFOLLOW`, falling
     back to `O_RDONLY | O_CREAT | O_EXCL | O_NOFOLLOW` + `fchmod(0o644)` —
     never `$TMPDIR`, which `nix develop` and sandboxes isolate per shell,
     defaulting to 4 slots) acquired around each live capture in
     `adapters/voice_live.py`, `adapters/voice-moq-native/test_live.py`, and
     `adapters/moq-native/test_adapter.py` so multiple concurrent `quest test`
     tasks or parallel checkouts cannot launch 11 real-time Chromium instances
     simultaneously.
2. **Parallelize sequential netns test suites**:
   - Parallelize the 8 sequential captures in `adapters/moq-native/test_adapter.py`
     (`test_clean`, `test_drain`, `test_rendition_switch`) via
     `ThreadPoolExecutor`, sharing the class-level stamped fixtures.
   - Parallelize independent subtests in `runner/test_voice_netem.py`
     (`test_live_rebind`, `test_blackouts_drop_every_packet`,
     `test_unfair_replies_void_the_run`, `test_missing_live_rebind_aborts_run`)
     via `ThreadPoolExecutor` and scale fixture-only rebind/blackout timings
     down (mirroring `runner/test_runner.py`'s `test_anchored_steps` scaling)
     while keeping real `tc` behavior and `test_steps_do_not_wait_for_a_new_process`
     unchanged.
3. **Trim redundant unscored test work**:
   - Parameterize synthetic utterance length by scenario kind in
     `adapters/voice_live.py` (2.5 s for `clean`/`cold-connect`/`tts-blackout`,
     4 s for `pareto-1500-*`, 6.5 s for `nat-rebind`/`aec`) and remove the
     redundant `moq-js-relay` `tts-blackout-500` call in
     `adapters/voice-moq-js/test_live.py` (retaining `tts-blackout-2000` on both
     rows and `tts-blackout-500` on `moq-js-direct`), leaving reply-length
     margins to `/quest/m0/voice-live-impairment-margin.md`.
   - Guard `npm ci --prefix adapters/webrtc-mediasoup-sfu` (`quest.toml`),
     `bun install --cwd adapters/voice-webrtc-livekit --frozen-lockfile`
     (`quest.toml`), and `bun install --cwd site --frozen-lockfile`
     (`site/test/run`) behind a lockfile SHA-256 stamp in `node_modules/` so
     unchanged lockfiles skip full reinstalls.
4. **Verify**:
   - Run `just check` and `just ci` uncached (`--no-cache`) on affected suites
     and confirm wall-time reduction and zero self-contention failures.

## Hosts

- linux - live netns and Chromium tests run on Linux

## Related

- [Scope quest.toml cache paths and move MoQ JS bundles to adapter builds](/quest/m0/scope-quest-test-cache-and-bundles.md) - prevents unrelated commits from running these suites at all
- [Bundle LiveKit and mediasoup JS dependencies in Nix](/quest/m1/nix-bundle-sfu-js.md) - later replaces the LiveKit and mediasoup `npm ci`/`bun install` steps with Nix fixed-output `node_modules` while `site` keeps its lockfile guard
- [Lengthen live Voice synthetic replies and keep 1,000 ms step margin](/quest/m0/voice-live-impairment-margin.md) - coordinates live Voice synthetic clip lengths
- [moq-dev/bench#163](https://github.com/moq-dev/bench/issues/163) - busy-host impairment failures in live Voice suites
