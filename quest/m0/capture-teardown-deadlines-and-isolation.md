# [M] Harden capture teardown, A/V supervisor deadlines, and SIGTERM cleanup

## Goal

Guarantee that interrupted, timed-out, or failing A/V and Voice captures never
orphan namespaces or their child processes on `SIGTERM`, `SIGKILL`, or `SIGINT`,
never hang indefinitely on post-origin deadlocks, and cleanly release temporary
control, PulseAudio room, and staging directories on `SIGTERM` as well as
`SIGINT`.

## Plan

Verified gaps across `runner/` and `adapters/chromium/room.py`:

- `runner/batch.py` already wraps graders in `setpriv --pdeathsig KILL` plus
  `ORPHAN_GUARD` and masks `SIGINT` across `Popen`, but `runner/supervisor.py`
  spawns the live capture `unshare` with `start_new_session=True` and no
  parent-death signal or interrupt mask. Killing the runner with `SIGTERM`,
  `SIGKILL`, or `SIGINT` during spawn leaves the capture namespace and all of
  its adapter processes alive as orphans.
- Neither `runner/__main__.py` nor `runner/voice/run.py` handles `SIGTERM`, so
  a terminated runner skips `TemporaryDirectory` cleanup for `/tmp/moq-bench-*`
  control dirs and multi-gigabyte `stage/tmp*` staging trees.
- `adapters/chromium/room.py` creates its PulseAudio runtime directory under
  `/tmp` (`tempfile.TemporaryDirectory(prefix="bench-")`), which is left behind
  when the PID namespace is killed by `SIGKILL`.
- A/V `runner/transport.py:supervise()` enforces `STARTUP_MS` until
  `origin.json` appears and `DRAIN_MS` once one role exits, but has no overall
  wall-clock capture deadline if both roles deadlock after `origin.json`.
- Voice `runner/voice/network.py` only starts `drain_deadline` when `caller`
  exits (ignoring an early-exiting `agent`), and its fixed `max_step + 40s`
  deadline does not scale with requested `min_latency_ms` / `max_latency_ms`
  budgets.

Adapters intentionally leave per-role timeouts and child process reaping to the
runner's private PID namespace (`unshare --pid --fork --kill-child`), so this
quest does not add redundant adapter-side timeouts or `try/finally` wrappers.

Implementation steps:

1. **Unify parent-death reaping and `SIGINT`/`SIGTERM` teardown in `runner/`**:
   - Extract the shared `setpriv --pdeathsig KILL` + `ORPHAN_GUARD` prefix and
     `hold_interrupts()` helper (masking both `SIGINT` and `SIGTERM`) into a
     shared module or `runner/netns.py`, and use it in both `runner/batch.py`
     and `runner/supervisor.py:launch()`.
   - Make `hold_interrupts()` a no-op when called off the main thread
     (`threading.current_thread() is not threading.main_thread()`) so pooled
     `ThreadPoolExecutor` live tests (`adapters/voice_live.py`,
     `adapters/moq-native/test_adapter.py`, `adapters/voice-moq-native/test_live.py`,
     `runner/test_voice_netem.py`) never raise
     `ValueError: signal only works in main thread of the main interpreter`.
   - Install a clean `SIGTERM` handler in `runner/__main__.py` and
     `runner/voice/run.py` (translating `SIGTERM` into `SystemExit(143)` once
     outside `hold_interrupts()`) so `with exclusive()`, `staged()`,
     `workspace()`, and `TemporaryDirectory(prefix="moq-bench-")` always unwind
     and remove staging/control directories unless `--keep-failed` was set.
   - Keep `adapters/chromium/room.py`'s PulseAudio socket directory inside the
     runner-owned short `/tmp/moq-bench-*` control tree (or another short dir
     reaped by the runner's `TemporaryDirectory`, staying under the 108-byte
     Unix socket path limit) so `SIGKILL` of the capture namespace cannot leave
     stray `/tmp/bench-*` directories behind.

2. **Add overall A/V capture deadline and symmetric Voice drain/budget deadlines**:
   - In `runner/transport.py:supervise()`, enforce a deterministic overall
     wall-clock deadline once `origin` is recorded (`warmup_s + scored_s +
     (min_latency_ms or 0) / 1000 + drain_margin`, plus `STARTUP_MS` before
     `origin`) so a mutual post-origin deadlock raises `TimeoutError` and tears
     down both namespaces cleanly instead of hanging forever.
   - In `runner/voice/network.py:run()`, trigger the 20 s `drain_deadline`
     whenever `len(running) == 1` (symmetrically for either `caller` or `agent`
     exiting first), and include `(int(min_latency) + int(latency)) / 1000`
     headroom in the overall profile `deadline` so large-budget runs (such as
     `pareto-1500-3000` with `SETTLE_MS`) do not hit false timeouts on slower
     external Linux hosts.

3. **Verify**:
   - Add unit tests in `runner/test_runner.py`, `runner/test_batch.py`, and
     `runner/test_voice.py` covering:
     - `SIGTERM` and `SIGKILL` of a runner subprocess both leaving zero
       surviving descendant processes from `runner/supervisor.py`, and
       `SIGTERM` cleanly removing staging and control temp directories,
     - `hold_interrupts()` succeeding cleanly when invoked from a worker thread,
     - A/V `supervise()` timing out cleanly on a two-role post-origin deadlock,
     - Voice `network.py` draining symmetrically when `agent` exits early and
       scaling its deadline with latency budgets,
     - `adapters/chromium/room.py` leaving no stray `/tmp/bench-*` directory
       after the capture namespace is killed.
   - Run `just check` and `just ci`.

## Hosts

- linux - unprivileged namespaces, `setpriv --pdeathsig`, and netem runner tests run on Linux

## Related

- [Unify PhaseSupervisor, moq-relay launcher, and A/V scenario definitions](/quest/m3/unify-phase-supervisor-and-av-profiles.md) - shares `runner/netns.py`, `runner/transport.py`, and `runner/voice/network.py`
