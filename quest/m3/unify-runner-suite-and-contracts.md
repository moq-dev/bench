# [M] Unify A/V and Voice runner pipelines, declarative adapter specs, and contract checks

## Goal

Collapse duplicated orchestration, CLI filtering, adapter capability metadata,
and manifest/impairment validation between `runner/` (A/V) and `runner/voice/`
into one shared execution pipeline (`runner/pipeline.py`) and one shared
contract module (`runner/contract.py`) driven by declarative row traits, so
adding a new protocol adapter requires one row declaration instead of
scattering adapter-name conditionals across verification and synthetic
generators — while preserving all published epoch-1 evidence files, CLI
compatibility, and `AGENTS.md` anti-tamper gates.

## Plan

Verified runner and contract duplication on `main`:

- **Duplicated suite runner orchestration & inconsistent CLI knobs**:
  `runner/__main__.py:run()` and `runner/voice/run.py:run_voice()` independently
  implement the same 10-step flow (validate latency bounds, detect diagnostic
  mode and create `Diagnostic`, filter cells while preserving each selected
  adapter's `clean` control, check executable bits, enter `exclusive()` +
  `staged()`, filter resumable jobs via `diagnostic.pending()`, invoke
  `build()`, stamp inputs, invoke `measure()`, write `index.json`). Meanwhile
  CLI ergonomics diverge: A/V uses `--scenario` and `--suite`, whereas Voice
  uses `--profile` and offers no `--group` filter over Voice scenario groups
  (`dropout`, `budget`, `reply`, `connect`, `rebind`, `echo`).
- **Hardcoded adapter-name special cases instead of declarative row traits**:
  `runner/matrix.py:Row` and `runner/voice/matrix.py:VoiceRow` define separate
  dataclasses with overlapping fields (`transport`, `topology`, `components`,
  `presentation`, `can_floor_min`, `can_cap_max`). Beyond those fields,
  `runner/voice/contract.py` (`expected.name in ("ws-opus", "webrtc-pion-p2p")`,
  `expected.name == "webrtc-chrome-tuned"`) and `publish/synthetic_voice.py`
  (`cell.adapter in ...`, `cell.adapter.startswith("moq-js")`,
  `cell.adapter == "webrtc-livekit-sfu"`) branch on literal adapter names
  instead of declarative traits on the row spec.
- **Duplicated verification & clock-parsing primitives**:
  `runner/transport.py`, `runner/voice/contract.py`, and
  `runner/voice/impairment.py` each re-implement `PIN` regex matching, veth
  IPv4:port endpoint parsing, role manifest merging, version/MOQ-revision
  checking, latency-budget checking, and directional `2 * crossed >= encoded`
  byte-floor enforcement. Similarly, `grader/grade.py:clocks()` and
  `grader/voice/score.py:_clock()` duplicate the monotonic audio sample-clock
  parser (`origin_ms` + `audio: [{sample, capture_ms}]`).

Implementation steps:

1. **Extract `runner/contract.py` for shared row traits and verification primitives**:
   - Define `RowBase` (`transport`, `topology`, `components`, `presentation`,
     `can_floor_min`, `can_cap_max`) inherited by A/V `Row` and Voice
     `VoiceRow`.
   - Add explicit declarative traits on `VoiceRow` (`requires_opus_mode`,
     `requires_red_fec`, `aec_mode_label`, `directory`) so
     `runner/voice/contract.py` and `publish/synthetic_voice.py` check row
     capabilities instead of hardcoding adapter names.
   - Move shared anti-tamper validators into `runner/contract.py`: `PIN`,
     `verify_endpoint()`, `verify_versions()`, `verify_opus_mode()`,
     `verify_latency_bounds()`, `verify_byte_floor()`, and `merge_manifests()`.
   - Update `runner/transport.py`, `runner/voice/contract.py`, and
     `runner/voice/impairment.py` to call `runner/contract.py` while keeping
     every existing error context (`@netns.checked`, `mismatch(...)`) and
     published epoch-1 artifact (`impairment.report.json`, `backend.json`,
     `adapter.json`) byte-compatible.
   - Extract the shared monotonic audio sample-clock parser into
     `grader/audio.py:read_clock()` and use it from `grader/grade.py`,
     `grader/voice/score.py`, and `runner/voice/presentation.py`.

2. **Extract `runner/pipeline.py` for unified suite execution and CLI filtering**:
   - Implement a single `execute(suite, output, ...)` pipeline covering latency
     bound validation, diagnostic detection, Clean-preserving cell selection,
     executable verification, `exclusive()` + `staged()` + `resume` rechecking,
     adapter pre-building, stamping, `measure()`, and atomic `index.json`
     emission.
   - Migrate both `runner/__main__.py` and `runner/voice/run.py` onto
     `runner/pipeline.py`.
   - Align diagnostic CLI flags across both suites: support `--scenario` on
     `runner.voice` (keeping `--profile` as a backward-compatible alias) and
     add `--group` filtering on `runner.voice` (matching A/V `--suite`, derived
     from `policy.toml` scenario `kind` / `publish/voice.json` groups) while
     keeping `python3 -m runner` and `python3 -m runner.voice` invocation
     compatibility intact for `.github/workflows/bench.yml` and
     `site/test/workflow.test.ts`.

3. **Verify**:
   - Add unit tests in `runner/test_runner.py`, `runner/test_voice.py`, and
     `grader/test_golden.py` covering shared `runner/contract.py` checks,
     declarative `VoiceRow` traits (confirming a synthetic new row passes
     validation without touching `contract.py`), `runner.voice --scenario` /
     `--group` selection, and `grader/audio.py:read_clock()`.
   - Confirm emitted `index.json`, `adapter.json`, `impairment.report.json`,
     and `backend.json` formats stay identical for epoch 1.
   - Run `just check` and `just ci`.

## Waiting

- Maintainer: should `python3 -m runner` also expose a top-level `voice` subcommand (alongside `doctor` and `prefetch`, mirroring `python3 -m publish --suite voice`) while keeping `python3 -m runner.voice` as an alias, or keep A/V and Voice strictly separate module entrypoints?
  - Add `python3 -m runner voice` as a first-class subcommand while keeping `python3 -m runner.voice` unchanged as an alias (Recommended) - unifies contributor CLI discovery under one entrypoint (`runner doctor`, `runner prefetch`, `runner ...`, `runner voice ...`) without breaking `bench.yml` or existing docs.
  - Keep `python3 -m runner` and `python3 -m runner.voice` strictly separate module entrypoints - avoids any positional-path vs subcommand ambiguity on `python3 -m runner`, while still sharing `runner/pipeline.py` and unified `--scenario`/`--group` flags internally.

## Hosts

- linux - two-netns runner and Voice contract test suites run on Linux

## Related

- [Unify PhaseSupervisor, moq-relay launcher, and A/V scenario definitions](/quest/m3/unify-phase-supervisor-and-av-profiles.md) - unifies the underlying netns phase loop and A/V scenario declarations
- [Enforce complete component version pins across all A/V and Voice adapters](/quest/m0/complete-adapter-version-pinning.md) - adds `VoiceRow.components` and `MOQ_REV` verification unified by `runner/contract.py`
- [Fix external Linux host isolation, batch CPU detection, and local moq overrides](/quest/m0/external-linux-isolation-and-moq-override.md) - shares diagnostic `moq` revision verification in `runner/contract.py`
- [Verify Voice kernel netem seeds, bidirectional traffic, and atomic cache unpacking](/quest/m0/voice-seed-readback-and-cache-atomicity.md) - shares lock scoping and Voice impairment verification in `runner/voice/`
- [Harden capture teardown, A/V supervisor deadlines, and SIGTERM cleanup](/quest/m0/capture-teardown-deadlines-and-isolation.md) - installs unified `SIGTERM` teardown around `runner/pipeline.py`
- [Add one-command repro CLI, preflight doctor, and quest-free just recipes](/quest/m1/one-command-repro-and-doctor.md) - adds `doctor` and `prefetch` subcommands to `runner/__main__.py`
