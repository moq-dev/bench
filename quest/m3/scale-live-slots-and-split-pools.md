# [S] Scale live capture slots to host capacity and split browser vs. native pools

## Goal

Eliminate multi-minute `live_slot()` queueing stalls across concurrent worktrees
and agents by replacing the hardcoded 4-slot `/tmp/moq-bench-live-slots` pool in
`adapters/live_slots.py` with host-scaled, separate `"browser"` and `"native"`
pools and a convoy-free slot acquisition loop, without weakening real-time test
isolation or touching published benchmark locking (`runner/host.py:exclusive`).

## Plan

Grounded in 7-day ClickHouse telemetry (`v_host_gate_runs` / `v_host_waits`,
2026-12-28 audit): on the 128-core / 502 GiB `azure-arm` host, 8 live suites
(~65 real-time capture cells per `just ci`) funnel through 4 host-wide `flock`
files (`adapters/live_slots.py:COUNT = 4`), causing `moq-native` (14.2 CPU-s
avg) to hit **700.2 s p95 wall time**, `voice-moq-js` **531.4 s**,
`voice-webrtc-livekit-live` **446.5 s**, and `voice-webrtc-chrome` **428.1 s**
while holding `quest gate` slots and blocking `quest test`'s `phase = "fast"`
barrier. On `azure-x64`, `quest gate` accumulated **75,036 s queue wait** and
**47,999 s load wait** in 7 days.

Settled decisions (2026-12-28, agent audit):

- ✅ Split `live_slot(pool=...)` into independent `"browser"` and `"native"`
  pools under distinct directories (`/tmp/moq-bench-live-slots-browser` and
  `/tmp/moq-bench-live-slots-native`) so non-browser Go/Rust suites never
  contend with Chromium calls and new pools never collide with
  `/tmp/moq-bench-live-slots/{0..3}` owned by older checkouts (rejected: keep
  one shared pool; reuse `/tmp/moq-bench-live-slots` with nested subdirs).
- ✅ Scale each pool's slot count from host CPU and RAM with explicit env
  overrides (`BENCH_LIVE_SLOTS_BROWSER`, `BENCH_LIVE_SLOTS_NATIVE`) instead of
  hardcoding `COUNT = 4` (rejected: raise `COUNT` to a higher static constant).
- ✅ Replace the single-slot unconditional blocking fallback (`offset == COUNT`
  blocking on `first % COUNT`) with a jittered non-blocking sweep across all
  slots in the pool so waiters take the first slot that frees up instead of
  convoying behind one slow call (rejected: keep single-slot blocking fallback).

Implementation steps:

- **Refactor `adapters/live_slots.py`**:
  - Replace the single `COUNT = 4` / `ROOT = Path("/tmp/moq-bench-live-slots")`
    globals with named pools (`"browser"` and `"native"`), each mapped to its
    own `/tmp/moq-bench-live-slots-<pool>` directory with the existing
    `O_NOFOLLOW`, `0o755` dir / `0o644` file, and atomic-rename multi-user
    safety guarantees intact.
  - Compute default slot counts from host resources via `os.cpu_count()` and
    `psutil.virtual_memory().total`:
    - `browser`: `max(4, min(16, cores // 4, ram_gib // 4))` (overridable via
      `BENCH_LIVE_SLOTS_BROWSER`).
    - `native`: `max(8, min(32, cores // 2, ram_gib // 2))` (overridable via
      `BENCH_LIVE_SLOTS_NATIVE`).
    - Fail loud on invalid (non-positive / non-integer) env override values.
  - Expose `pool_size(pool="browser")` and `live_slot(pool="browser")`.
  - Ensure `_directory(pool, count)` creates any missing slot files up to
    `count` safely without unlinking or replacing already-locked inodes (so
    concurrent processes with different env overrides or host upgrades remain
    race-free).
  - Replace the single-slot blocking wait in `live_slot()` with a non-blocking
    round-robin scan across all `count` slots, sleeping a short jittered
    interval (e.g., 20–30 ms) between full sweeps when all slots are busy, so
    every waiter claims the first slot that becomes available.
- **Route live test suites to their matching pool**:
  - `adapters/voice_live.py`: add class attribute `SLOT_POOL = "browser"` on
    `Live`, pass `pool=cls.SLOT_POOL` to `live_slot()` and cap the local
    `ThreadPoolExecutor` to `min(len(cells), pool_size(cls.SLOT_POOL))` (capped
    per suite, e.g., `<= 8`, so one suite cannot monopolize every slot on small
    hosts).
  - Set `SLOT_POOL = "native"` on non-browser Voice suites
    (`adapters/voice-websocket-tcp/test_live.py`,
    `adapters/voice-webrtc-pion/test_live.py`).
  - Update `adapters/moq-native/test_adapter.py` and
    `adapters/voice-moq-native/test_live.py` to use `live_slot("native")` and
    `min(len(cells), pool_size("native"), 8)` workers.
  - Keep Chromium-based suites (`adapters/voice-moq-js/test_live.py`,
    `adapters/voice-webrtc-chrome/test_adapter.py`,
    `adapters/voice-webrtc-livekit/test_live.py`, `adapters/test_build.py`) on
    `live_slot("browser")`.
  - Keep published benchmark locking (`runner/host.py:exclusive`) untouched
    (`AGENTS.md` Rule 5).
- **Validation**:
  - Extend `adapters/test_live_slots.py` to test separate `"browser"` and
    `"native"` pools, host-scaled defaults and env overrides (including invalid
    override rejection), symlink refusal on both pool directories and slot
    files, and convoy-free acquisition (when slot 0 stays locked and slot 1
    releases, a waiter targeting slot 0 first acquires slot 1 immediately).
  - Run `python3 -m unittest -v adapters.test_live_slots`, `just check`, and
    `just ci` on Linux.

## Hosts

- linux - cross-process `flock` slot pooling and live netns capture suites run on Linux

## Related

- [Diagnose and fix voice-moq-js memory spikes and live test failures](/quest/m3/fix-voice-moq-js-memory-and-flakes.md) - pairs with higher browser concurrency so `voice-moq-js` stays within host RAM budgets
- [Narrow quest.toml cache scopes, align live test tiers, and drop duplicate Cargo release builds](/quest/m3/narrow-test-cache-and-tier-live-suites.md) - complements slot scaling by reducing redundant live runs in PR tier
