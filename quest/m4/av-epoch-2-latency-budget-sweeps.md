# [M] Wire MoQ bounded auto delay and add A/V Epoch 2 latency-budget sweeps

## Goal

Wire decoupled `(min, max)` bounded automatic playout delay into the MoQ native
and JS A/V adapters (`moq play --delay auto --delay-min/--delay-max` and
`@moq/watch` `delay: { min, max }`), enable `can_decoupled=True` on all MoQ A/V
rows, and declare a 3-tier latency-budget sweep on `av-bloat` (`interactive`
max 250 ms, `game-stream` 200–1000 ms, `live-2s` 500–2000 ms) in staged A/V
Epoch 2 (`profiles/epoch-2/`), propagating budget metadata through `runner/`
and `publish/` without altering immutable Epoch 1.

## Plan

Decided 2026-12-29 (maintainer, `/quest-plan`):

- ✅ Plan A/V latency-budget sweeps using newly landed
  [moq-dev/moq#13803](https://github.com/moq-dev/moq/issues/13803) (`#14000`
  Rust/CLI + `#14779` JS `@moq/watch`), bundled into staged A/V Epoch 2
  (`quest/m4/`) before a single unified Epoch 2 cutover (rejected: defer to A/V
  Epoch 3; reopen A/V Epoch 1).
- ✅ Sweep `av-bloat` across 3 budgets — `interactive` (`max_latency_ms = 250`,
  no floor), `game-stream` (`200–1000 ms`), and `live-2s` (`500–2000 ms`) —
  using declarative sweeps rather than duplicating `scenarios.toml` link
  blocks, adding ~31 cells (~1.5 h on 8 cores) where WebRTC, MoQ, QMux WS,
  LL-HLS, and HLS all meet on one frontier (rejected: sweep both `av-bloat` and
  `cellular-deep` across 3 tiers for ~62 cells; sweep both across 2 tiers).

Implementation steps:

- **Wire decoupled `(min, max)` bounds in MoQ A/V adapters** (`AGENTS.md` Rules
  1, 3, 8):
  - **`adapters/moq-native/adapter.py`**: when `--min-latency-ms` or
    `--max-latency-ms` is passed, invoke `moq play` with `--delay <ms>ms` when
    both bounds are equal, or `--delay auto` with `--delay-min <min>ms` and/or
    `--delay-max <max>ms` when decoupled or one-sided. Record runtime-observed
    `latency_budget` (`requested_min_ms`, `requested_max_ms`, `applied_min_ms`,
    `applied_max_ms`) from the player's manifest/config (never hardcoding
    constants if `moq play` rejects or clamps a bound; fail loud on invalid
    bounds `> 10s` or `min > max`). Confirm `LINGER` (`15s`) outlasts the
    maximum swept budget (`2s`) plus the `av-bloat` queue (`1s`).
  - **`adapters/moq-js-relay/page.js`** (shared by `moq-js-direct`,
    `moq-js-relay`, and `moq-js-ws`): when `--min-latency-ms` or
    `--max-latency-ms` is passed, construct `Watch.Player` with
    `delay: Watch.Clock.Duration.millis(fixed)` if both bounds are equal, or
    `delay: { ...(min !== null ? { min: Watch.Clock.Duration.millis(min) } : {}), ...(max !== null ? { max: Watch.Clock.Duration.millis(max) } : {}) }`
    for bounded automatic delay. Wait `TAIL_MS + Math.max(minLatencyMs ?? 0, maxLatencyMs ?? 0)`
    before stopping capture, and populate `latency_budget` from live runtime
    inspection of `player.sync.in.delay` / `player.sync.out`.
  - **`runner/matrix.py`**: set `can_decoupled=True` on `moq-native-direct`,
    `moq-native-relay`, `moq-js-direct`, and `moq-js-relay` (and `moq-js-ws` if
    already registered, so this quest and
    Add MoQ JS QMux WebSocket playback arm
    remain order-independent). Keep `webrtc-*` at
    `can_floor_min=True, can_cap_max=False` (WebRTC enforces `min` via
    `jitterBufferTarget` and reports `applied_max_ms: null`) and `hls-ll` /
    `hls-classic` at `can_floor_min=False, can_cap_max=False` (so
    `supports_budget()` skips them on swept budget variants while their stock
    `av-bloat` cells remain on the same frontier).
- **Add declarative Epoch 2 latency-budget sweeps** (`profiles/epoch-2/`):
  - In `profiles/epoch-2/policy.toml` (leaving `profiles/epoch-1/` untouched),
    update the 3 Epoch 2 presets:
    - `[presets.interactive]`: remove `min_latency_ms = 0` and keep
      `max_latency_ms = 250` so `applied_budget(None, 250) == (None, None)` for
      WebRTC, avoiding redundant default captures while MoQ enforces the
      250 ms skip ceiling.
    - `[presets.game-stream]`: `min_latency_ms = 200`, `max_latency_ms = 1000`.
    - `[presets.live-2s]`: `min_latency_ms = 500`, `max_latency_ms = 2000`.
  - Declare `[sweeps]` (`av-bloat = ["interactive", "game-stream", "live-2s"]`)
    in `profiles/epoch-2/policy.toml` and teach `runner/matrix.py` (when loading
    Epoch 2 via `--epoch 2`) to derive `av-bloat-interactive`,
    `av-bloat-game-stream`, and `av-bloat-live-2s` from `[scenarios.av-bloat]`
    without duplicating `scenarios.toml` entries.
  - Ensure `Cell.profile_data()`, `duration_s`, `runner/bundle.py`,
    `runner/transport.py`, and `grader/` handle swept scenario names cleanly
    (preserving `name = "av-bloat"` or explicit swept scenario identity in
    `profile.toml` and `impairment.report.json`, and verifying exact
    `latency_budget` enforcement on every seed).
- **Publish swept budget metadata** (`publish/`, `profiles/av/schema.toml`):
  - Update `publish/run.py`, `publish/report.py`, and `publish/synthetic.py` so
    swept Epoch 2 scenarios carry `base_scenario = "av-bloat"`, `preset`,
    `min_latency_ms`, and `max_latency_ms` in `run.json` alongside retained
    Epoch 1 compatibility (`AGENTS.md` Rule 6). Ensure `publish/report.py`
    displays budget bounds neutrally beside paired coverage, freeze, latency,
    and VMAF metrics (`AGENTS.md` Rules 6–7).
- **Tests & live validation**:
  - Add unit tests in `runner/test_runner.py`, `adapters/moq-native/test_adapter.py`,
    `adapters/moq-js-relay/test_evidence.py`, and `publish/test_publish.py`
    covering decoupled `(min, max)` CLI/JS wiring, `Row.supports_budget()` /
    `applied_budget()` (confirming WebRTC skips `av-bloat-interactive` and runs
    `game-stream` / `live-2s`, MoQ runs all 3, and HLS skips all 3), and Epoch 2
    swept `run.json` generation.
  - Run live Linux `tc netem` captures (`--epoch 2`, seed 1) on
    `av-bloat-interactive`, `av-bloat-game-stream`, and `av-bloat-live-2s` for
    `moq-native-direct`, `moq-js-relay`, and `webrtc-chrome-p2p` (game-stream
    and live-2s), verifying runtime `latency_budget` observations and anti-bypass
    checks pass.
  - Run `just check` and `just ci`.

## Waiting

- moq-dev/moq: wait until [moq-dev/moq#15051](https://github.com/moq-dev/moq/issues/15051) (report applied playout delay mode and min/max bounds in `moq play --metrics` so `adapters/moq-native/adapter.py` can populate `adapter.json` `latency_budget` from live runtime inspection per `AGENTS.md` Rule 3) lands on `moq-dev/moq` `main`. Check: [moq-dev/moq#15051](https://github.com/moq-dev/moq/issues/15051) is closed on upstream `main` and `moq play --output-video ... --metrics ...` summary emits applied delay bounds (bumping `flake.lock` is the first resume step on PR `#335`).

## Hosts

- linux - live two-netns netem captures and adapter latency-budget verification run on Linux

## Related

- [Render A/V latency-budget frontiers on bench.moq.dev](/quest/m4/av-latency-frontier-site.md) - site frontier plots consuming the Epoch 2 swept `run.json` metadata
- [Add LL-HLS and classic HLS playback arms](/quest/m4/hls-and-ll-hls-arms.md) - appears at stock defaults on the same `av-bloat` frontier
- [Verify Epoch 2 HLS, QMux WebSocket, latency budgets, and TCP bufferbloat](/quest/m4/verify-epoch-2-hls-ws-and-bundle.md) - unified Epoch 2 rehearsal and cutover
