# [S] Move heavy multi-scenario live netem matrices to async nightly and release-gate tiers

## Goal

Cut `just ci` live-suite CPU burn by ~20–30 CPU-hours/week, reduce live-slot
and `quest gate` queue contention (60.2h/week aggregate wait across gate and
slot pools), and slash peak host RAM (currently 41.6 GiB) by moving
`voice-netem` out of `pr` tier, splitting full multi-scenario live adapter
matrices into fast blocking `gate` smoke vs scheduled `nightly` / `release-gate`
sweeps, and narrowing `voice-corpus-live` triggers—while landing a scheduled
nightly runner job so full-matrix regressions are caught within 24 hours and
enforcing `just ci-release` before release promotion.

## Plan

7-day telemetry grounding (`moq-dev/bench`, 145 merged PRs):
- Browser-pool live suites (`/tmp/moq-bench-live-slots-browser`): `voice-moq-js`
  ran 380 times (15.9h wall, avg 151s; 13–19 real-time Chromium+Bun calls with
  11.5s replies per run) and `voice-webrtc-chrome` ran 323 times (9.6h wall,
  avg 108s; 9 Chromium-pair = 18 headless Chromium instances per run), alongside
  `voice-webrtc-livekit-live`, `voice-staged-live`, `moq-js-ws-live`, and
  `build-live`.
- Native-pool live suites (`/tmp/moq-bench-live-slots-native`):
  `voice-websocket-tcp-netem` ran 295 times (10.4h wall, avg 127s; 10–12 calls
  with 16s replies), alongside `voice-webrtc-pion-live`, `voice-moq-native-netem`,
  and `moq-native`.
- `quest gate` CPU queuing plus both live-slot pools totaled 60.2h/week wait
  (aggregate; ClickHouse telemetry does not separate browser vs native slot wait)
  and peaked at 41.6 GiB host RAM.
- `voice-netem` (`runner/test_voice_netem.py`) currently runs real Linux
  two-netns `tc netem` captures inside `tier = "pr"`, even though `netem-oracle`
  and `cross-traffic` are already `tier = "gate"`.
- `voice-corpus-live` (`grader/voice-calibrate --verify --all-epochs`) runs
  `registry.SELECTABLE` (active + staged epochs only, not historical Epoch 1)
  with 6 × ~1.6 GiB ViSQOL/ASR/DNSMOS/AECMOS workers on 23.4% of PRs.

Implementation steps (once the tiering policy below is settled):

- **Land scheduled nightly execution unified with `m7` before or alongside moving any suite out of `gate`** (decided 2027-01-02 by maintainer):
  - Share the single Sun–Thu `0 8 * * 0-4` secret-free nightly schedule inside
    `.github/workflows/bench.yml` with
    [Add nightly upstream quick tracking for moq-dev/moq](/quest/m7/nightly-upstream-quick-tracking.md)
    (rather than creating a competing second scheduled workflow that violates
    `site/test/workflow.test.ts:69-73` or widens the `public-bench` runner
    group): add a secret-free `nightly-tests` job (and `action=nightly`
    dispatch) running `quest test --tier nightly --all` on `main` under the
    same `concurrency: { group: bench, cancel-in-progress: false, queue: max }`
    guard, updating `site/test/workflow.test.ts` (`lines 69-85`, `212`) so
    only Friday (`0 8 * * 5`) and Saturday (`0 8 * * 6`) schedules publish
    runs while Sun–Thu runs secret-free nightly checks (`quick` +
    `nightly-tests`) and fails loud on regressions.
- **Move `voice-netem` from `tier = "pr"` to `tier = "gate"`**:
  - Update `[tests.voice-netem]` in `quest.toml` to `tier = "gate"` so
    `just check` stays purely fast unit/contract/static checks.
- **Split heavy live adapter matrices into fast `gate` smoke vs `nightly` / `release-gate` full sweeps**:
  - For each multi-scenario live netem suite (`voice-moq-js`,
    `voice-websocket-tcp-netem`, `voice-webrtc-chrome`,
    `voice-webrtc-livekit-live`, `voice-webrtc-pion-live`,
    `voice-moq-native-netem`, `moq-native`, `moq-js-ws-live`, `build-live`,
    `voice-staged-live`):
    - Keep a slim `gate` smoke task (1–2 representative short-duration cells:
      e.g., `clean` + one primary impairment/rebind with short 3–4s synthetic
      replies) proving transport wiring, netns isolation, and runtime manifest
      observations in ~15–25s with bounded browser/native RAM.
    - Move the full multi-scenario matrices (all blackout sweeps, AEC room,
      cold-connect RTT ladders, multi-adapter `build-live` capture, and
      `voice-staged-live`) to `tier = "nightly"` in `quest.toml` (which
      `release-gate` automatically includes).
- **Keep `quest.toml` `after` dependencies tier-valid & narrow `voice-corpus-live`**:
  - Remove every task that moves out of `gate` (e.g., `voice-staged-live`,
    `build-live`, `moq-js-ws-live`, `voice-webrtc-pion-live`,
    `voice-moq-native-netem`) from `[tests.voice-corpus-live]`'s `after` list
    (Quest rejects a `gate` task whose `after` references a `nightly` task) —
    or move `voice-corpus-live` itself to `tier = "nightly"` per the maintainer
    choice below.
  - Keep `grader/voice-calibrate --verify --all-epochs` intact (since
    `verification_epochs()` covers active + staged epochs only) and strictly
    narrow its `paths` to Voice calibration/scoring/profile files (removing
    unrelated `runner/` and A/V paths).
- **Require unified `just ci-release` before release promotion**:
  - Align with `decouple-suite-cache-scopes-and-drop-all-from-ci.md` on the
    single Linux-only `just ci-release` recipe (keeping today's unconditional
    `uname -s != Linux` refusal before running `quest test --tier release-gate
    --all "$@"`) in `justfile`, `AGENTS.md:21`, `publish/README.md`, and
    `.githooks/pre-push` on `release/*` pushes.
- Update `test_cache.py` to cover all split `quest.toml` tasks and verify
  `quest check`, `just check`, `just ci`, and `just ci-release` on Linux.

## Waiting

- Maintainer: How should heavy multi-scenario live netem suites and `voice-corpus-live` be tiered between blocking `gate` and scheduled `nightly` / `release-gate`?
  - Slim 1–2 cell live smoke per adapter in `gate`, full scenario matrices + `voice-staged-live` in scheduled `nightly` / `release-gate`, and keep narrowly-scoped `voice-corpus-live` in `gate` (Recommended) - cuts live-suite CPU and browser/native slot pressure by ~75% per push while keeping per-PR transport smoke and active/staged calibration blocking and catching full-matrix regressions nightly and before release promotion
  - Move all live adapter suites and `voice-corpus-live` to scheduled `nightly` / `release-gate`, keeping `gate` limited to `netem-oracle`, `cross-traffic`, and `voice-netem` - maximum PR CPU savings (~90%), trading off per-PR live adapter transport and calibration checks for 24h nightly + pre-release detection
  - Keep full multi-scenario live matrices and `voice-corpus-live` in `gate`, and only move `voice-netem` from `pr` to `gate` - smallest policy change, but leaves heavy browser and native matrices burning ~30+ CPU-h/week whenever shared Voice/runner files change

## Hosts

- linux - live two-netns netem and calibration suites run on Linux

## Required

- [Verify and cut over to Voice Epoch 4](/quest/m3/verify-voice-epoch-4.md) - freezes live Voice suite structure until Epoch 4 cutover completes
- [Decouple A/V and Voice cache scopes and eliminate redundant pre-push runs](/quest/m9/decouple-suite-cache-scopes-and-drop-all-from-ci.md) - decouples task triggers and introduces `just ci-release` before splitting `gate` vs `nightly` tasks

## Related

- [Add nightly upstream quick tracking for moq-dev/moq](/quest/m7/nightly-upstream-quick-tracking.md) - shares the Sun–Thu `0 8 * * 0-4` secret-free nightly schedule in `.github/workflows/bench.yml`
- [Prune Voice Epoch 3 adapter compat branches and staged test chains](/quest/m3/prune-voice-epoch-3-compat.md) - removes duplicate Epoch 3/4 live invocations after cutover
