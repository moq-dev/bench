# [S] Fix runner isolation edge cases and MoQ native/JS-direct adapter gaps

## Goal

Close verified edge-case bugs in A/V and Voice runner isolation and MoQ
adapters from
[#261](https://github.com/moq-dev/bench/pull/261),
[#273](https://github.com/moq-dev/bench/pull/273),
[#275](https://github.com/moq-dev/bench/pull/275), and
[#283](https://github.com/moq-dev/bench/pull/283): prevent `finally:
runner_dir.rename(evidence)` from masking primary errors, match Voice's
`is_symlink()` capture guards on A/V outputs and role manifests, harden
`runner/supervisor.py` tool lookup and dead env vars, validate relay-accepted
ALPN and JSON `null` metrics in `adapters/moq-native/adapter.py`, and add
`moq-js-direct` `receiver`-mode test coverage—gated behind the A/V Epoch 1
launch.

## Plan

Grounded in direct code inspection of `HEAD` during the 2026-12-29 24-hour PR
audit:

- **Guard `finally: runner_dir.rename(evidence)` & match symlink checks
  (#275, #283)**:
  - In `runner/transport.py:271-273` and `runner/voice/run.py:64-66`, guard
    `runner_dir.rename(evidence)` inside `finally:` so if an adapter created a
    non-empty `work/evidence`, an `OSError(ENOTEMPTY)` cannot mask a primary
    `ChangedInputs` or `compiler_trap` exception (and still fails loud when no
    primary exception was active, cleaning up `runner_dir` cleanly).
  - Add `is_symlink()` / regular-file checks in `runner/transport.py:274-276`
    before moving A/V receiver outputs (`video.y4m`, `audio.wav`,
    `timestamps.json`), matching Voice's `runner/voice/presentation.py:17-21`,
    and reject symlinked role manifest/metadata files before reading in both
    suites.
- **Tighten `runner/supervisor.py` and remove dead env fallbacks (#275, #283)**:
  - Guard `shutil.which(tool) is None` in `runner/supervisor.py:33` with a
    clear `RuntimeError` instead of crashing with `TypeError` in `shlex.quote`.
  - Handle `BrokenPipeError` on `supervisor.stdin.write(...)` cleanly so an
    early `unshare` exit surfaces the real child stderr/`CalledProcessError`.
  - Remove dead `BENCH_MOQ_REVISION` (`runner/fixtures/voice:169`) and
    `BENCH_VOICE_RECOVERY_TIMEOUT_MS` (`adapters/voice_session.py:18`) env
    fallbacks that `runtime_env()` strips.
- **Fix `adapters/moq-native/adapter.py` & cover `moq-js-direct` `receiver`
  mode (#261, #273)**:
  - At `adapters/moq-native/adapter.py:433-441`, on `moq-native-relay` `peer`,
    assert that the relay-accepted `transport` from `accept()` matches
    `link["transport"]` instead of silently overwriting `manifest["transport"]`.
  - At `adapters/moq-native/adapter.py:194-215`, guard explicit JSON `null`
    values in `schema.get("transport")`, `media.get("clock")`, and `audio`
    fields, and verify `record.get("status") == "ok"` before converting a
    `summary` record into `"manifest"`.
  - Add `receiver`-mode test coverage for `adapters/moq-js-direct/run` (in
    `adapters/test_build.py` or a focused unit/live test) so `moq-js-direct`'s
    server-sender branch (`estimates(manifest["publisher_reports"])` and
    role-owned manifest fields) actually executes in `just ci`.
- **Validation**:
  - Add regression tests in `runner/test_runner.py`, `runner/test_voice.py`,
    `adapters/moq-native/test_adapter.py`, and `adapters/test_build.py`
    covering adapter-created `work/evidence`, symlinked A/V capture outputs,
    missing `bun` in `compiler_trap`, JSON `null` CLI metrics, relay ALPN
    mismatch rejection, and `moq-js-direct` `receiver` mode.
  - Run `just check` and `just ci` on Linux.

## Required

- [Publish the first A/V run and launch bench.moq.dev](/quest/m1/site-and-schedule.md) - freezes A/V adapter and runner paths until Epoch 1 launches

## Hosts

- linux - A/V and Voice runner isolation and MoQ adapter tests run on Linux
