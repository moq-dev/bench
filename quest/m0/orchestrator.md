# [L] Dual 1:1 network impairment suite and anti-tamper orchestrator

## Goal

Define the epoch-versioned `moq-shaper` network impairment profiles (`profiles/`)
covering both the Bufferbloat & dynamic-rate suite and the LiveTok-parity lossy
& capped suite, and build the runner orchestrator (`runner/`) that executes
`(adapter, scenario, seed)` runs with strict anti-bypass, runtime-manifest,
Clean sanity gate, host-contention lock, and all-or-nothing publication checks.

## Plan

Decided 2026-12-17 (maintainer, `/quest-plan`): ✅ dual 1:1 suite separating
`moq-shaper` bufferbloat/dynamic-rate profiles from LiveTok-parity lossy/capped
profiles, with structural anti-tamper enforcement so agents cannot silently
bypass impairments, fall back to wrong codecs/transports, cherry-pick single
noisy runs, or publish partial matrices.

Decided 2026-12-19 (maintainer, `/quest-run`, advisor verdict revise on
[moq-dev/moq#12631](https://github.com/moq-dev/moq/pull/12631)): ✅ enforce
anti-bypass from `shaper.report.json`'s per-direction `up.bytes`/`down.bytes`
against measured media bytes, since that floor is only known after the run
(rejected: a combined up+down `moq-shaper --min-bytes` exit floor, which can hide
a bypassed direction on asymmetric profiles; per-direction
`--min-up-bytes`/`--min-down-bytes` flags duplicating the report).

Implementation steps:

- **Pin `moq-shaper` in `flake.nix`:** bump the `moq` flake input once
  `moq-shaper` is exported in `moq-dev/moq`'s `flake.nix` and add
  `moq.packages.${system}.moq-shaper` to `devShells.default`.
- **Epoch-versioned impairment profiles (`profiles/epoch-1/`):**
  - Group `bufferbloat`: `clean` (`near-zero`), `cellular-step`,
    `cellular-bursty`, `cellular-deep`, `av-bloat`, `av-staircase` (each
    sender-impaired and receiver-impaired where directional).
  - Group `livetok-parity`: `3g` (1.5 Mbps, 75 ms one-way, 0.5% loss),
    `lossy-wifi` (8 Mbps, 60 ms one-way, 5% loss), `low-bw` (700 kbps, 40 ms),
    `bw-drop` (4 Mbps → 700 kbps for 20 s → 4 Mbps), each sender-impaired and
    receiver-impaired.
- **Adapter contract & anti-tamper orchestrator (`runner/`):**
  - Define a uniform adapter CLI/interface (`--mode`, `--input-video`,
    `--input-audio`, `--output-video`, `--output-audio`, `--shaper-addr`,
    `--manifest-out`, `--timestamps-out`).
  - Hold an exclusive host benchmark lock (`lock.py`/TS lock) and sample host +
    per-process CPU/RSS throughout each run; void runs on host CPU saturation.
  - Run 3 fixed deterministic seeds per `(adapter, scenario)` cell and aggregate
    median + IQR/range.
  - Run `moq-shaper --report <file>` and verify `moq-shaper` exited 0 (its
    built-in exit `verify` of forwarding and profile phases passed) AND the
    impaired direction's `up.bytes`/`down.bytes` in the report is `>= 50%` of
    measured encoded media bytes in that direction (voiding any run where ICE
    or a TCP fallback bypassed the shaper).
  - Validate `adapter.json` against the strict contract: negotiated video codec
    == H.264, audio codec == Opus, transport matches row declaration, pinned
    versions/SHAs present, ICE/hop target matches `moq-shaper`'s listen port.
  - Enforce Clean baseline sanity gate (720p, ≥29 fps, VMAF/ViSQOL floors, lip
    sync within ±30 ms, ≥98% received frame coverage) before counting impaired
    scenarios.
  - Implement all-or-nothing run packager: refuses to emit a publishable index
    bundle if any required `(adapter, scenario, seed)` cell failed, voided, or
    mixed epochs.
- **Unit & negative tests (`quest.toml` `pr` tier):**
  - Test that the validator rejects a shaper-bypass mock, a VP8 codec mismatch,
    a missing `adapter.json` field, a Clean baseline failure, a contended-host
    flag, and a partial matrix.

## Waiting

- moq-dev/moq: `moq-shaper` exported in `flake.nix` with per-direction `--report` byte counters and a WebRTC ICE non-bypass test ([moq-dev/moq#12631](https://github.com/moq-dev/moq/pull/12631), from `quest/0.22.x/media-transport-bench/shaper-flake-and-ice.md`). Check: moq-dev/moq#12631 is merged, `nix build github:moq-dev/moq#moq-shaper` succeeds, and `moq-shaper --help` lists `--report`.

## Closes

- [moq-dev/bench#3](https://github.com/moq-dev/bench/issues/3)
