# [S] Move heavy multi-scenario live netem matrices to async nightly and release-gate tiers

## Goal

Cut `just ci` wall time from p95 17.2 m (max 39.6 m, 12/63 recent runs > 10 m)
to `< 3 m` — meeting Vision `kixel-ai/quest#3220`'s 10-minute `main` merge
ceiling — while cutting live-suite CPU burn by ~20–30 CPU-hours/week, cutting
host `gate-queue` contention (28.0 h/week wait in 7d telemetry; 82.4% of
implementing agent wall time in `quest gate`), and slashing peak host RAM
(41.6 GiB → `< 8 GiB`): move `voice-netem` out of `pr` tier, split `build-live`
unit vs live captures, split full multi-scenario live adapter matrices into
fast adapter-scoped 1-cell `gate` smoke vs scheduled `nightly` / `release-gate`
sweeps, and move `voice-corpus-live` (204–327 s serial critical path, 12.4 GiB
RAM, 0/24 failures) and `voice-staged-live` to `tier = "nightly"` /
`release-gate` — backed by a scheduled Sun–Thu `bench.yml` `nightly-tests` job
and mandatory `just ci-release` before release promotion.

## Plan

Decided 2027-01-02 (maintainer, `/quest-plan` for Vision update
`kixel-ai/quest#3220` superseding the pre-#3220 drop-if-fast deferral):

- ✅ Tier unconditionally (do NOT defer behind `m3` physics speedups): keep a
  slim adapter-scoped 1-cell wiring smoke per adapter in `gate`, and move full
  multi-scenario live adapter matrices, `voice-staged-live`, `build-live` live
  captures, and `voice-corpus-live` into `tier = "nightly"` (which
  `release-gate` / `just ci-release` includes automatically), backed by the
  Sun–Thu `bench.yml` `nightly-tests` job (rejected: keeping full live matrices
  and `voice-corpus-live` blocking `gate`, which violates the 10-minute merge
  ceiling; moving all adapter wiring smoke out of `gate`).
- ✅ Move `voice-corpus-live` (`grader/voice-calibrate --verify --all-epochs`:
  p50 204 s, p95 327 s, 12.4 GiB RAM, 4.34 h CPU in 3 d, 0/24 failures in 14 d)
  to `tier = "nightly"` (still runnable on demand via `just voice-verify` and
  mandatory in `just ci-release`), removing its serial `after = [...]`
  critical-path tail from `gate`.
- ✅ Split `adapters/test_build.py` (`build-live`, 30–63 s, 2.65 h CPU in 3 d)
  into fast `Cache` unit tests (`tier = "pr"`, `~1 s`) and
  `Live.test_captures_build_nothing` (5 real browser/SFU captures,
  `tier = "nightly"` / `release-gate`).

Telemetry grounding (`moq-dev/bench`, 7-day & 3-day ClickHouse audit):
- `just ci` (3 d): 63 runs, p50 3.27 m, **p90 16.78 m, p95 17.18 m, max
  39.59 m**, with **12/63 runs (19%) exceeding 10 minutes**.
- Implementing sessions (14 d): **170.5 h of 206.9 h (82.4%)** spent in
  `quest gate` run + queue wait (`gate-queue` alone waited 28.0 h in 7 d).
- Browser-pool live suites (`/tmp/moq-bench-live-slots-browser`, 7 d):
  `voice-moq-js` (11.15 h wall, 8.31 h CPU, p50 99–138 s, p95 169–378 s),
  `voice-webrtc-chrome` (6.85 h wall, p50 73–89 s, p95 111–259 s, 18 headless
  Chromium instances/run), `voice-webrtc-livekit-live` (6.39 h wall, p50 69 s),
  `voice-staged-live` (2.80 h wall, 5.28 h CPU, max 1996 s), `build-live`
  (2.37 h wall, 3.12 h CPU), `moq-js-ws-live` (0.93 h wall).
- Native-pool live suites (`/tmp/moq-bench-live-slots-native`, 7 d):
  `voice-websocket-tcp-netem` (8.10 h wall, p50 65–73 s, p95 96–352 s),
  `voice-moq-native-netem` (6.91 h wall, 5.34 h CPU, p50 71 s), `moq-native`
  (5.71 h wall, p95 309 s), `voice-webrtc-pion-live` (3.59 h wall).
- `voice-netem` (`runner/test_voice_netem.py`) currently runs real Linux
  two-netns `tc netem` captures inside `tier = "pr"` (p50 41–53 s, 2.42 h/7 d).
- `voice-corpus-live` (`grader/voice-calibrate --verify --all-epochs`) runs
  serially `after` five live suites, adding 3.4–5.5 m and 12.4 GiB RAM with
  0/24 failures in 14 d.

Implementation steps:

- **Land scheduled nightly execution unified with `m7` before or alongside moving any suite out of `gate`** (decided 2027-01-02 by maintainer):
  - Share the single Sun–Thu `0 8 * * 0-4` secret-free nightly schedule inside
    `.github/workflows/bench.yml` with
    [Add nightly upstream quick tracking for moq-dev/moq](/quest/m7/nightly-upstream-quick-tracking.md)
    (rather than creating a competing second scheduled workflow that violates
    `site/test/workflow.test.ts:69-73` or widens the `public-bench` runner
    group): add a secret-free `nightly-tests` job (and `action=nightly`
    dispatch) running `quest test --tier nightly --all` on `main` under the
    same `concurrency: { group: bench, cancel-in-progress: false, queue: max }`
    guard, explicitly excluding `measure`, `upload`, `build`, and `deploy` when
    `inputs.action == 'nightly'` (matching `action == 'quick'`), and updating
    `site/test/workflow.test.ts` so only Friday (`0 8 * * 5`) and Saturday
    (`0 8 * * 6`) schedules publish runs while Sun–Thu and `action=nightly` run
    only secret-free nightly checks (`quick` + `nightly-tests`) and fail loud
    on regressions.
- **Move `voice-netem` from `tier = "pr"` to `tier = "gate"`**:
  - Update `[tests.voice-netem]` in `quest.toml` to `tier = "gate"` so
    `just check` stays purely fast unit/contract/static checks.
- **Split heavy live adapter matrices into fast 1-cell `gate` smoke vs `nightly` / `release-gate` full sweeps**:
  - For each multi-scenario live netem adapter suite (`voice-moq-js`,
    `voice-websocket-tcp-netem`, `voice-webrtc-chrome`,
    `voice-webrtc-livekit-live`, `voice-webrtc-pion-live`,
    `voice-moq-native-netem`, `moq-native`, `moq-js-ws-live`):
    - Keep a slim `gate` smoke task (1 representative short-duration `clean`
      call with short 2–3 s synthetic reply, `os = ["linux"]`) proving
      transport wiring, netns isolation, and runtime manifest observations in
      ~10–20 s with bounded browser/native RAM, triggered only when that
      adapter's own files or shared runner plumbing change.
    - Move the full multi-scenario matrices (all blackout sweeps, NAT rebind,
      AEC room, cold-connect RTT ladders, rendition switches) to
      `tier = "nightly"` in `quest.toml` (which `release-gate` /
      `just ci-release` automatically includes).
  - Split `adapters/test_build.py`: move fast `Cache` unit tests (`~1 s`) into
    a `tier = "pr"` task (`build-cache`) and move `Live.test_captures_build_nothing`
    (`build-live`, 5 real browser/SFU captures) to `tier = "nightly"`
    (`os = ["linux"]`).
  - Move `voice-staged-live` to `tier = "nightly"` (`os = ["linux"]`).
- **Move `voice-corpus-live` to `tier = "nightly"` & keep `after` tier-valid**:
  - Move `[tests.voice-corpus-live]` to `tier = "nightly"` (`os = ["linux"]`),
    keep `just voice-verify` (`quest test --only voice-corpus-live`) working on
    demand, keep `after` limited to `nightly`-valid live tasks (or drop
    unnecessary `after` dependencies once nightly runs standalone), and narrow
    its `paths` strictly to Voice calibration/scoring/profile files (removing
    unrelated `runner/` and A/V paths).
- **Require unified `just ci-release` before release promotion**:
  - Align with `decouple-suite-cache-scopes-and-drop-all-from-ci.md` on the
    single Linux-only `just ci-release` recipe (keeping today's unconditional
    `uname -s != Linux` refusal before running `quest test --tier release-gate
    --all "$@"`) in `justfile`, `AGENTS.md:21`, `publish/README.md`, and
    `.githooks/pre-push` on `release/*` pushes.
- Update `test_cache.py` to cover all split `quest.toml` tasks and verify
  `quest check`, `just check`, `just ci`, and `just ci-release` on Linux.

## Hosts

- linux - live two-netns netem and calibration suites run on Linux

## Required

- [Verify and cut over to Voice Epoch 4](/quest/m3/verify-voice-epoch-4.md) - freezes live Voice suite structure until Epoch 4 cutover completes
- [Decouple A/V and Voice cache scopes and eliminate redundant pre-push runs](/quest/m3/decouple-suite-cache-scopes-and-drop-all-from-ci.md) - decouples task triggers and introduces `just ci-release` before splitting `gate` vs `nightly` tasks

## Related

- [Accelerate Voice calibration, ViSQOL batching, and ONNX core utilization](/quest/m3/accelerate-voice-calibration-and-visqol.md) - makes nightly/release-gate `voice-corpus-live` and `just voice-verify` fast at the root
- [Eliminate blind adapter sleeps, uncompressed live-test durations, and 41.6 GiB Chromium RAM bloat](/quest/m3/eliminate-live-adapter-sleeps-and-ram-bloat.md) - eliminates sleeps, uncompressed test timers, and Chromium RAM bloat across both smoke and nightly matrices
- [Move slow PR grader proofs async and cut wasted perceptual subprocesses](/quest/m3/trim-pr-grader-proofs-and-wasted-perceptual-subprocesses.md) - tiers `LongAlignment` into the same `nightly` runner and trims wasted PR grader subprocesses
- [Split Linux netns tests out of PR runner suites and tier 20 s Cubic trough proofs async](/quest/m3/split-runner-netns-out-of-pr-and-tier-cubic-proofs.md) - moves remaining PR netns tests to `gate` and 20 s Cubic trough proofs to `nightly`
- [Add nightly upstream quick tracking for moq-dev/moq](/quest/m7/nightly-upstream-quick-tracking.md) - shares the Sun–Thu `0 8 * * 0-4` secret-free nightly schedule in `.github/workflows/bench.yml`
- [Prune Voice Epoch 3 adapter compat branches and staged test chains](/quest/m3/prune-voice-epoch-3-compat.md) - removes duplicate Epoch 3/4 live invocations after cutover
