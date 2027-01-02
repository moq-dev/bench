# [M] Eliminate blind adapter sleeps, uncompressed live-test durations, and 41.6 GiB Chromium RAM bloat

## Goal

Fix the root causes of 100–151 s live-suite runtimes, 60.2 h/week slot queue
waits, and 41.6 GiB host RAM peaks across `adapters/` and live netem test
suites — replacing uncompressed real-time test schedules, class-wide 11.5–16 s
synthetic replies, sequential multi-class capture barriers, miscounted
`live_slots.py` Chromium concurrency, deep-copied `node_modules` in
`moq-js-build`, and busy-poll loops with lean, completion-driven, accurately
budgeted execution — cutting live-suite wall time, CPU burn, and host RAM at
the root without weakening any `AGENTS.md` Rule 1–8 invariant.

## Plan

Decided 2027-01-02 (maintainer & orchestrator, `/quest-plan` codebase audit):

- ✅ Order this quest after
  [Prune Voice Epoch 3 adapter compat branches and staged test chains](/quest/m3/prune-voice-epoch-3-compat.md)
  so all live-test and adapter optimizations land cleanly on the single
  Epoch 4+ path without editing throwaway Epoch 3 compat branches or duplicate
  `&& BENCH_VOICE_EPOCH=4 ... -kStagedRebind` chains.
- ✅ Keep `adapters/voice-websocket-tcp/caller.go:318` `sleepUntil(player.end)`
  intact in production captures so `runner/voice/presentation.py:108-111`
  (`active_ms` inside `wire_bytes_series.jsonl`) and
  `publish/resources.py:92-99` (`cpu_per_s` fairness vs browser rows) remain
  exact, and eliminate the ~104 s dead idle in
  `adapters/voice-websocket-tcp/test_live.py` via **per-profile `REPLY_S`**
  instead (rejected: deleting `sleepUntil(player.end)`, which fails closed on
  `active_ms` and skews `cpu_per_s`).
- ✅ Never replace A/V `TAIL_MS` (`10000`) or Voice `QUEUE_TAIL_MS` (`2000`)
  with a short idle/silence heuristic that could amputate delayed tail frames
  during real 5.2 s `cellular-deep` queues or 2 s blackouts (`AGENTS.md` Rules
  1, 4, 6), and keep `adapters/voice-webrtc-chrome/peer.js:182`'s `SETTLE_MS`
  poll intact on production WebRTC Voice rows (`min_latency_ms == 0` is the
  epoch default, and `settled()` waits for 1 s of converged jitter-buffer
  playout); exit drain early ONLY on a genuine transport/stream end-of-stream
  signal (sender finished AND track/stream closed with playout drained).
- ✅ Keep all `Early`-compressed impairment schedules strictly test-only in
  `adapters/voice_live.py` (never altering `profiles/` or production
  `runner/voice/matrix.py`).

Implementation steps:

- **Compress live-test durations & flatten sequential test barriers
  (`adapters/voice_live.py`, `adapters/voice-*/test_*.py`,
  `adapters/moq-js-ws/test_live.py`, `adapters/moq-native/test_adapter.py`,
  `runner/test_voice_netem.py`)**:
  - Share `runner/test_voice_netem.py:29-40`'s test-only `Early`-compressed
    schedule pattern inside `adapters/voice_live.py`: compress ONLY the
    pre-rebind lead-in (`rebind_ms` from `5000 ms` → `1000 ms`, saving 4 s per
    rebind call) while keeping `recovery_timeout_ms` above the measured
    Chromium/Pion ICE restart latency (`>= 8000 ms`, per
    `profiles/voice-epoch-4/policy.toml:24-27`) and sufficient speech duration
    for every cell that asserts rebind recovery (`ice_restarts >= 1`). Reserve
    short `recovery_timeout_ms` (`~2000 ms`) and short `SPEAK_S` (`~2.0 s`)
    strictly for dedicated offline/give-up outage tests (`*GivesUp` /
    `*Offline` with 100% post-rebind loss where recovery cannot occur),
    preserving real kernel `tc netem` loss windows, real `ip addr` rotation,
    and anti-bypass checks.
  - Make `REPLY_S` **per-profile** in `adapters/voice_live.py:57,97` and every
    Voice adapter live test (`voice-moq-js`, `voice-websocket-tcp`,
    `voice-moq-native`): use short `2.0–3.0 s` replies for `clean`,
    `cold-connect-*`, `nat-rebind`, and `blackout-*`, reserving `11.5–16 s`
    replies strictly for `tts-blackout-*` where `verify_impairment(...,
    require_live_reply=True)` requires `unsent_share >= 0.5`
    (`runner/voice/impairment.py:67-68`).
  - Flatten sequential `setUpClass` and synchronous test-method capture
    barriers into single pooled waves: fold `test_impairments_share_a_blind_normal_call`
    (`adapters/voice-webrtc-chrome/test_adapter.py:139`) and `test_aec`
    (`adapters/voice-webrtc-livekit/test_live.py:47`) into their parallel
    capture pools, parallelize `clean` + `av-bloat` in
    `adapters/moq-js-ws/test_live.py:51-57`, and fold/shorten
    `test_killed_exporter` (`adapters/moq-native/test_adapter.py:350`).
- **Replace blind adapter waits with genuine EOS / event-driven waits
  (`adapters/`)**:
  - In `adapters/moq-js-relay/page.js:8,151` and `adapters/moq-js-direct/run:25,77`,
    end the post-`sent` drain as soon as the MoQ receiver observes genuine
    track/broadcast close and playout drain (keeping `TAIL_MS = 10000` strictly
    as the upper cap when packets remain in flight).
  - In `adapters/voice-webrtc-livekit/session.mjs:11,81`, stop adding
    unsupported `config.max_latency_ms` (`750–1000 ms`) to `/drain` (leaving
    `adapters/voice-webrtc-chrome/peer.js:182`'s `SETTLE_MS` convergence wait
    unchanged so production WebRTC Voice measurements remain identical).
  - Replace 5–50 ms `time.sleep` file-polling loops in
    `adapters/control.py:25`, `adapters/chromium/browser.py:104-105`,
    `adapters/voice-moq-js/agent.ts:37,64`, and
    `adapters/voice-websocket-tcp/outage.go:42` with event-driven waits
    (`inotify` / `fs.watch` / pipes or sockets).
- **Fix the 41.6 GiB RAM peak & per-cell adapter overhead
  (`adapters/live_slots.py`, `adapters/voice-moq-js/`, `adapters/moq-js-build`,
  `runner/build.py`)**:
  - Update `adapters/live_slots.py` to weight slots by **actual Chromium
    process count** (`2` browser slots for 2-Chromium calls like
    `webrtc-chrome-*`, `webrtc-livekit-*`, `webrtc-mediasoup-*`, `moq-js-relay`,
    `moq-js-ws`; `1` slot for 1-Chromium calls like `voice-moq-js`,
    `moq-js-direct`; `native` pool for native rows — fixing
    `adapters/test_voice_staged.py:19-20` and putting
    `runner/test_voice_netem.py` onto the `native` pool). Acquire multi-slot
    allocations in strictly ascending slot-index order (or release-all on
    contention) to guarantee deadlock freedom, and cap total host Chromium
    processes to a real RAM budget (target peak RSS `< 12 GiB` vs `41.6 GiB`),
    covering multi-slot acquisition and deadlock safety in
    `adapters/test_live_slots.py`.
  - In `adapters/voice-moq-js/page.js:353`, upload captured downlink PCM via
    local HTTP POST (matching `adapters/chromium/driver.mjs:253`) instead of
    base64-encoding full PCM over Playwright CDP IPC; in
    `adapters/voice-moq-js/run:193`, skip spawning `ffmpeg` when
    `speaker["rate"] == 48000` (matching `adapters/chromium/browser.py:82`),
    and avoid spawning `openssl req` on every call (`run:46`).
  - In `adapters/moq-js-build:54-63`, stop deep-copying hundreds of MB of
    third-party `node_modules` via `xargs -0 cp -r`: symlink third-party
    packages from `$BENCH_MOQ_MODULES/node_modules` while preserving `@moq/*`
    workspace links into `$tmp/js/*` (verified by `adapters/test_build.py`),
    and parallelize independent adapter builds in `runner/build.py:6-11`.
- **Verification**:
  - Record `>= 5` alternating A/B `quest gate` trials (or full live-suite
    wall-clock & peak RSS before/after measurements) covering `voice-moq-js`,
    `voice-webrtc-chrome`, `voice-websocket-tcp-netem`, `moq-js-ws-live`, and
    `build-live`.
  - Run `just check` and `just ci`.

## Hosts

- linux - live two-netns netem browser and native adapter suites run on Linux

## Required

- [Verify and cut over to Voice Epoch 4](/quest/m3/verify-voice-epoch-4.md) - freezes Voice adapter and test inputs until the rehearsed Epoch 4 cutover completes
- [Prune Voice Epoch 3 adapter compat branches and staged test chains](/quest/m3/prune-voice-epoch-3-compat.md) - removes pre-Epoch-4 adapter forks and duplicate `BENCH_VOICE_EPOCH=4` test chains first

## Related

- [Move heavy multi-scenario live netem matrices to async nightly and release-gate tiers](/quest/m3/tier-heavy-live-matrices-and-calibration-async.md) - evaluates any remaining tiering only after root-cause sleeps and RAM bloat are fixed
- [Share moq-js-build artifacts across worktrees via runner/build_cache.py](/quest/m3/share-moq-js-build-cache-across-worktrees.md) - evaluates cross-worktree caching only after `moq-js-build` stops deep-copying `node_modules`
- [Harden A/V adapters, shared Chromium/WAV framing, and Rule 3/8 integrity lints](/quest/m3/harden-av-adapters-and-integrity-lints.md) - sibling `adapters/chromium/browser.py` and `adapters/control.py` changes
- [Fix Voice adapter Epoch 4 rebind/outage, AEC overlap, and room.py IPC bugs](/quest/m3/fix-voice-adapter-epoch4-and-room-ipc.md) - sibling Voice adapter fixes
