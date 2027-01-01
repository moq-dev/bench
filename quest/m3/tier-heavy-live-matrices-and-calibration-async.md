# [S] Move heavy multi-scenario live netem matrices and all-epoch calibration to async tiers

## Goal

Cut `just ci` live-suite CPU burn by ~25–35 CPU-hours/week, eliminate the 60.2h/week
live-slot contention queue, and slash peak host RAM (currently 41.6 GiB) by moving
`voice-netem` out of `pr` tier and splitting full multi-scenario live adapter
matrices and `--all-epochs` Voice corpus calibration into async `nightly` /
`release-gate` tiers while preserving fast blocking smoke coverage on every PR
and mandatory full verification before `release/bench` promotion.

## Plan

7-day telemetry grounding (`moq-dev/bench`, 145 merged PRs):
- `voice-moq-js` ran 380 times (15.9h wall, avg 151s; 13–19 real-time Chromium+Bun
  calls with 11.5s replies per run), `voice-websocket-tcp-netem` ran 295 times
  (10.4h wall, avg 127s; 10–12 calls with 16s replies), and `voice-webrtc-chrome`
  ran 323 times (9.6h wall, avg 108s; 9 Chromium-pair = 18 headless Chromium
  instances per run), all contending on `/tmp/moq-bench-live-slots-browser`.
- `voice-netem` (`runner/test_voice_netem.py`) currently runs real Linux two-netns
  `tc netem` captures inside `tier = "pr"`, even though `netem-oracle` and
  `cross-traffic` are already `tier = "gate"`.
- `voice-corpus-live` (`grader/voice-calibrate --verify --all-epochs`) runs full
  ViSQOL + Sherpa-ONNX ASR + DNSMOS + AECMOS across every epoch (1, 3, and 4)
  with 6 × ~1.6 GiB workers on 23.4% of PRs, even though published epochs are
  immutable and SHA-256 locked.

Implementation steps (once the tiering policy below is settled):

- **Move `voice-netem` from `tier = "pr"` to `tier = "gate"`**:
  - Update `[tests.voice-netem]` in `quest.toml` to `tier = "gate"` so `just check`
    remains purely fast unit/contract/static checks (running cleanly without
    real-time netem timers).
- **Split heavy live adapter matrices into fast `gate` smoke vs `nightly` / `release-gate` full sweeps**:
  - For each multi-scenario live netem suite (`voice-moq-js`, `voice-websocket-tcp-netem`,
    `voice-webrtc-chrome`, `voice-webrtc-livekit-live`, `voice-webrtc-pion-live`,
    `voice-moq-native-netem`, `moq-native`, `moq-js-ws-live`, `build-live`,
    `voice-staged-live`):
    - Keep a slim `gate` smoke task (1–2 representative short-duration cells:
      e.g., `clean` + one primary impairment/rebind with short 3–4s synthetic
      replies) that proves transport wiring, netns isolation, and runtime manifest
      observations in ~15–25s with minimal browser RAM.
    - Move the full multi-scenario matrices (all blackout sweeps, AEC room,
      cold-connect RTT ladders, multi-adapter `build-live` capture, and
      `voice-staged-live`) to `tier = "nightly"` / `release-gate` in `quest.toml`.
- **Scope `voice-corpus-live` calibration**:
  - Keep active/staged-epoch calibration (`grader/voice-calibrate --verify` for
    active + staged epochs only) in `gate` strictly when calibration/alignment/scoring
    files or active/staged Voice profiles change, and move `--all-epochs`
    historical verification to `tier = "release-gate"` / `nightly`.
- **Add `just ci-release` and wire async scheduled verification**:
  - Add `just ci-release` (`quest test --tier release-gate --all`) to `justfile`
    and require it in `publish/README.md` before promoting `release/bench`.
  - Document and/or wire scheduled `nightly` runs of `quest test --tier nightly --all`
    on `main` so regressions in non-smoke scenarios are caught within 24 hours
    without blocking every PR push.
- Update `test_cache.py` to cover all new/split `quest.toml` tasks and verify
  `just check` and `just ci`.

## Waiting

- Maintainer: How should heavy multi-scenario live netem suites and `--all-epochs` Voice calibration be tiered between blocking `gate` and async `nightly`/`release-gate`?
  - Slim 1–2 cell live smoke in `gate` + full scenario matrices and `--all-epochs` calibration in `nightly`/`release-gate` (Recommended) - cuts live-suite CPU/RAM by ~75% per PR push while still catching transport/wiring regressions before merge and running full scenario coverage nightly and before release promotion
  - Move all live browser/netem adapter suites and `voice-corpus-live` directly to `nightly`/`release-gate`, keeping `gate` limited to `netem-oracle`, `cross-traffic`, and `voice-netem` - maximum PR CPU savings (~90%), trading off per-PR live adapter transport checks for nightly/pre-release detection
  - Keep full multi-scenario live matrices in `gate` and only move `voice-netem` from `pr` to `gate` and `--all-epochs` calibration to `release-gate` - smallest policy change, but leaves `voice-moq-js`/`voice-webrtc-chrome`/`voice-websocket-tcp-netem` burning ~35h/week on every shared-runner change

## Hosts

- linux - live two-netns netem and calibration suites run on Linux

## Required

- [Verify and cut over to Voice Epoch 4](/quest/m3/verify-voice-epoch-4.md) - freezes live Voice suite structure until Epoch 4 cutover completes
- [Decouple A/V and Voice cache scopes, drop `--all` from `just ci`, and run debug Cargo unit tests](/quest/m3/decouple-suite-cache-scopes-and-drop-all-from-ci.md) - decouples task triggers before splitting `gate` vs `nightly` tasks

## Related

- [Prune Voice Epoch 3 adapter compat branches and staged test chains](/quest/m3/prune-voice-epoch-3-compat.md) - removes duplicate Epoch 3/4 live invocations after cutover
