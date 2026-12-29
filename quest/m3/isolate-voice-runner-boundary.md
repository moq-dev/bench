# [M] Isolate Voice runner evidence, remove corpus.json from adapters, and pass direct WAVs

## Goal

Eliminate Voice profile, evidence, and ground-truth corpus leakage to adapters
by separating runner-private state from disjoint `caller`/`agent` output
directories, replacing `--input-dir` + `corpus.json` parsing across all Voice
adapters with direct read-only (`0o444`) audio file paths, making asset and AEC
policy metadata runner-stamped instead of adapter-echoed, and enforcing the
scrubbed adapter environment + compiler-free `PATH` guard (`AGENTS.md` Rules 2,
4, and 5) without changing published Voice schemas.

## Plan

Grounded in audit of `runner/voice/run.py`, `runner/voice/network.py`,
`adapters/voice_session.py`, `adapters/voice-*`, and `runner/fixtures/voice`:

- Today `runner/voice/network.py` passes `--output-dir work` to both `caller`
  and `agent`, while `work/evidence/{profile.toml,host.jsonl}`,
  `work/wire_bytes_series.jsonl`, `work/backend.json`, and `work/control/` all
  sit inside `work/`. `runner/fixtures/voice:146` only checks
  `(args.output_dir / "profile.toml").exists()` while `evidence/profile.toml` is
  readable one directory down, and `runner/fixtures/voice:190` reads
  `agent.events.jsonl` straight out of the shared `--output-dir`.
- `runner/voice/run.py:175` stamps the full Voice corpus into `source`
  (including `corpus.json` with ground-truth `transcript`,
  `normalized_transcript`, `entities`, `word_timestamps_ms`,
  `speech_windows_ms`, `pilot_seed`, `pilot_amplitude`, `pilot_chip_rate_hz`,
  and all 11 WAVs), never sets `0o444` permissions (unlike A/V
  `runner/__main__.py:140`), and passes `--input-dir source` to every adapter.
  Adapters only parse `corpus.json` to map asset IDs to WAV filenames, and
  `adapters/voice_session.py` + `adapters/voice-moq-js/run` duplicate
  `echo_gain(near, reply, rir, ...)` by giving the caller the agent's reply WAV.
- `runner/voice/run.py:_validate_role_assets` validates that adapters echoed
  `--uplink-asset`/`--downlink-asset` and `--aec-params` back in
  `<role>.metadata.json`, which only proves adapters copied their CLI flags.

Decided 2026-12-29 (afk, /quest-afk):

- ✅ Break the Voice adapter CLI contract (`--input-dir`, `--uplink-asset`,
  `--downlink-asset` → `--input-audio <wav>`, plus `--aec-rir-wav <wav>` and
  runner-computed `echo_gain` in `--aec-params` for `aec` caller only) so no
  Voice adapter ever sees `corpus.json`, transcripts, entities, pilot
  parameters, or the other role's WAV (rejected: keep `--input-dir` with a
  stripped `corpus.json` copy, which still exposes unnecessary metadata and
  forces JSON parsing in 6 adapters across Python, Go, Rust, and JS).
- ✅ Stamp `uplink_asset_id`, `downlink_asset_id`, and `aec` policy keys
  directly from the runner into `metadata.json` while keeping genuine runtime
  observations (`burst_origin_ms`, `render_tap`) in `<role>.metadata.json`
  (rejected: keep requiring adapters to echo their CLI arguments back).
- ✅ Keep `--aec-rir-wav` + precomputed `echo_gain` compatible with both
  Voice Epoch 3 (`voice-moq-js`'s Web Audio `ConvolverNode` + `room.py`) and
  staged Voice Epoch 4 (`quest/m3/voice-epoch-4-aec-room.md`'s unified
  `room.py`) so this quest runs cleanly in parallel with Epoch 4 work
  (rejected: wait on `voice-epoch-4-aec-room.md`).

Implementation steps:

- **Isolate runner-private Voice state and per-role output directories**
  (`runner/voice/run.py`, `runner/voice/network.py`, `runner/voice/contract.py`,
  `runner/voice/presentation.py`):
  - Separate `runner_dir` (runner-private: `profile.toml`, `host.jsonl`,
    `wire_bytes_series.jsonl`, `backend.json`, `stderr.log`) completely outside
    adapter directories, passing `profile.toml` + scenario policy to
    `runner.voice.network` via a stdin JSON payload (closed before spawning
    adapters) instead of disk files inside `work/` or `argv`.
  - Give each role its own disjoint directory (`work/caller/`, `work/agent/`)
    for `--output-dir`, `--manifest-out`, and `--events-out`, with `--control-dir`
    (a separate temp dir outside `work/`) as the only shared cross-role channel.
  - Mark every stamped Voice input WAV `0o444` (matching A/V) and keep
    `ctimes(source)` verification intact.
- **Replace `--input-dir` / `corpus.json` with direct read-only WAV flags**
  (`runner/voice/network.py`, `runner/voice/run.py`, `adapters/voice_session.py`,
  `adapters/voice-moq-js/run`, `adapters/voice-moq-native/src/{main,agent,caller}.rs`,
  `adapters/voice-websocket-tcp/{main,session,agent,caller}.go`,
  `adapters/voice-webrtc-pion/main.go`, `adapters/voice-webrtc-chrome/run`,
  `adapters/voice-webrtc-livekit/run`, `runner/fixtures/voice`):
  - Pass `--input-audio <abs-wav-path>` to each role: `caller` receives only
    the stamped uplink WAV; `agent` receives only the stamped downlink WAV.
  - For `aec` `caller` only, precompute `echo_gain(near, reply, rir,
    acoustic_delay_ms, enr_db)` in the runner, pass `--aec-rir-wav <abs-rir-path>`
    and `--aec-params` containing `{"acoustic_delay_ms", "far_lead_ms", "enr_db",
    "echo_gain"}` (so `voice_session.py` and `voice-moq-js/run` compute the
    impulse directly from `--aec-rir-wav` + `echo_gain` without touching
    `corpus.json` or the downlink reply WAV).
  - Delete `--input-dir`, `--uplink-asset`, `--downlink-asset`, and all
    `corpus.json` reading from `adapters/voice_session.py`,
    `adapters/voice-moq-js/run`, `adapters/voice-moq-native/src/main.rs`,
    `adapters/voice-websocket-tcp/`, `adapters/voice-webrtc-pion/`, and
    `runner/fixtures/voice`.
  - Stamp `uplink_asset_id`, `downlink_asset_id`, and `aec` policy keys
    (`rir_asset_id`, `acoustic_delay_ms`, `far_lead_ms`, `enr_db`) directly in
    `runner/voice/run.py`, removing `_validate_role_assets()` and rejecting any
    adapter attempt to overwrite runner-owned metadata keys (`scenario`,
    `scenario_kind`, `rebind_ms`, `uplink_asset_id`, `downlink_asset_id`,
    `rir_asset_id`, `acoustic_delay_ms`, `far_lead_ms`, `enr_db`).
- **Apply scrubbed allowlisted environment and compiler-free `PATH` traps**:
  - Reuse (or add if landing first) `runner/supervisor.py`'s `clean_env()` and
    compiler-trap `PATH` guard for Voice captures, allowing `bun` strictly for
    `*/.tmp/voice-moq-js/agent.js` on `moq-js-*` rows (matching
    `runner/test_build.py:built()`) and blocking `cargo`, `cc`, `esbuild`, `go`,
    `npm`, `npx`, `rustc` across all rows.
- **Update fixtures, docs, and tests**:
  - Fix `runner/fixtures/voice` so the caller receives the agent's `first_audio`
    timestamp through `--control-dir` instead of reading `agent.events.jsonl`
    from `--output-dir`.
  - Update `runner/voice/README.md`, `adapters/voice_live.py`,
    `adapters/voice-*/test_live.py`, `adapters/voice-webrtc-chrome/test_adapter.py`,
    `runner/test_voice.py`, and `runner/test_voice_netem.py`.
  - Add adversarial tests in `runner/test_voice_netem.py` proving neither
    `caller` nor `agent` can see `profile.toml`, `corpus.json`, transcripts,
    `wire_bytes_series.jsonl`, `host.jsonl`, the other role's WAV/manifest/events,
    or ambient `MOQ_*`/`HTTP_PROXY` env vars, and that invoking a compiler during
    capture fails loud.
  - Run `just check` and `just ci`.

## Hosts

- linux - two-netns Voice runner, Go/Rust/Node/Chromium adapter tests, and isolation tests run on Linux

## Related

- [Isolate A/V runner evidence, profile, and adapter environment](/quest/m3/isolate-av-runner-boundary.md) - sibling A/V isolation sharing `runner/supervisor.py`'s env/compiler-trap helpers
- [Voice Epoch 4: unify browser AEC room and recalibrate echo scenario](/quest/m3/voice-epoch-4-aec-room.md) - consumer of the simplified `--aec-rir-wav` + `echo_gain` AEC contract
- [Retire adapters/voice-moq-native into stock moq CLI and drop Cargo from flake.nix](/quest/m3/retire-voice-moq-native-crate.md) - eventually retires `adapters/voice-moq-native` altogether
- [Move L3/L4 socket anti-bypass into runner/netns.py and unify A/V and Voice supervision](/quest/m4/runner-owned-netns-anti-bypass.md) - downstream Epoch 2 supervision unification
