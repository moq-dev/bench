# [M] Harden capture teardown, A/V supervisor deadlines, and child cleanup

## Goal

Guarantee that interrupted, timed-out, or failing A/V and Voice captures never
orphan namespaces, browsers, SFUs, relays, or PulseAudio daemons, never hang
indefinitely on post-origin deadlocks, and cleanly release temporary control and
staging directories on `SIGTERM` as well as `SIGINT`.

## Plan

Verified gaps across `runner/` and `adapters/`:

- `runner/batch.py` already wraps graders in `setpriv --pdeathsig KILL` plus
  `ORPHAN_GUARD` and masks `SIGINT` across `Popen`, but `runner/supervisor.py`
  spawns the live capture `unshare` with `start_new_session=True` and no
  parent-death signal or interrupt mask. Killing the runner with `SIGTERM`,
  `SIGKILL`, or `SIGINT` during spawn leaves the capture namespace and all of
  its adapter processes alive as orphans.
- Neither `runner/__main__.py` nor `runner/voice/run.py` handles `SIGTERM`, so
  a terminated runner skips `TemporaryDirectory` cleanup for `/tmp/moq-bench-*`
  control dirs and multi-gigabyte `stage/tmp*` staging trees.
- A/V `runner/transport.py:supervise()` enforces `STARTUP_MS` until
  `origin.json` appears and `DRAIN_MS` once one role exits, but has no overall
  wall-clock capture deadline if both roles deadlock after `origin.json`.
- Voice `runner/voice/network.py` only starts `drain_deadline` when `caller`
  exits (ignoring an early-exiting `agent`), and its fixed `max_step + 40s`
  deadline does not scale with requested `min_latency_ms` / `max_latency_ms`
  budgets.
- Several adapter drivers leak child servers or hang on startup/rebind loops:
  `adapters/webrtc-mediasoup-sfu/driver.mjs` never stops `sfu.mjs` /
  `mediasoup-worker` on error or exit; `adapters/voice-webrtc-livekit/session.mjs`
  lacks `try ... finally` teardown for `livekit-server`, Chromium, `control`,
  and `openRoom()`, never closes `room` on normal completion, dereferences
  `peerHistory(server.logs).at(-1).split(':')` without guarding an empty list,
  and polls `/route` without a timeout; `adapters/voice-webrtc-pion/main.go`'s
  post-turn route wait ignores `live.Done()` and `p.failed`;
  `adapters/moq-js-relay/run` and `adapters/webrtc-livekit-sfu/run` leak
  `moq-relay` / `livekit-server` on startup errors and read stdout without a
  startup deadline; `adapters/chromium/driver.mjs:openRoom()` and
  `adapters/chromium/room.py` leave pipe FDs open and do not terminate the room
  process on error; and `runner/netns.py:Link` never closes its persistent `tc`
  and `ip` subprocess pipes.

Implementation steps:

1. **Unify parent-death reaping and `SIGINT`/`SIGTERM` teardown in `runner/`**:
   - Extract the shared `setpriv --pdeathsig KILL` + `ORPHAN_GUARD` prefix and
     `hold_interrupts()` helper (masking both `SIGINT` and `SIGTERM`) into a
     shared module or `runner/netns.py` and use it in both `runner/batch.py`
     and `runner/supervisor.py:launch()`.
   - Install a clean `SIGTERM` handler in `runner/__main__.py` and
     `runner/voice/run.py` (translating `SIGTERM` into `SystemExit(143)` once
     outside `hold_interrupts()`) so `with exclusive()`, `staged()`,
     `workspace()`, and `TemporaryDirectory(prefix="moq-bench-")` always unwind
     and remove staging/control directories unless `--keep-failed` was set.
   - Add an explicit `close()` / context-manager lifecycle on `runner/netns.py:Link`
     so persistent `tc -batch` and `ip -batch` pipes are closed and reaped on
     normal and error exits.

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

3. **Close child processes and bound wait loops across adapters**:
   - `adapters/webrtc-mediasoup-sfu/driver.mjs`: track the spawned `sfu` child
     and kill/reap it in a `finally` block (matching `adapters/webrtc-livekit-sfu/run`).
   - `adapters/voice-webrtc-livekit/session.mjs`: wrap both `agent()` and
     `caller()` resources (`server`, `page`, `control`, `room`) in
     `try ... finally`; guard `/route` when `peerHistory(server.logs)` is empty
     (returning `null` instead of throwing `TypeError`); and bound the `/route`
     wait loop with a deadline/cancellation check.
   - `adapters/voice-webrtc-pion/main.go`: select on `live.Done()` and
     `p.failed` inside the post-turn `interfaceOf(host)` wait loop instead of
     spinning indefinitely.
   - `adapters/moq-js-relay/run`, `adapters/voice-moq-js/run`, and
     `adapters/webrtc-livekit-sfu/run`: ensure startup helpers terminate their
     spawned `moq-relay` / `livekit-server` on any exception before returning,
     and bound startup stdout readiness reads with `select` + deadline.
   - `adapters/chromium/driver.mjs:openRoom()` and `adapters/chromium/room.py`:
     close `speaker` / `microphone` FDs in `finally`, await or kill `room` on
     `close()` / error so PulseAudio and its `/tmp/bench-*` dir never leak.

4. **Verify**:
   - Add unit tests in `runner/test_runner.py`, `runner/test_batch.py`, and
     `runner/test_voice.py` covering:
     - `SIGTERM` and `SIGKILL` of a runner subprocess leaving zero surviving
       descendant processes from `runner/supervisor.py` and cleaning up staging
       and control temp directories,
     - A/V `supervise()` timing out cleanly on a two-role post-origin deadlock,
     - Voice `network.py` draining symmetrically when `agent` exits early,
     - `Link.close()` leaving zero leaked `tc`/`ip` children,
     - `voice-webrtc-livekit` `/route` handling empty `peerHistory` without
       crashing.
   - Run `just check` and `just ci`.

## Hosts

- linux - unprivileged namespaces, `setpriv --pdeathsig`, and netem runner tests run on Linux

## Related

- [Unify PhaseSupervisor, moq-relay launcher, and A/V scenario definitions](/quest/m3/unify-phase-supervisor-and-av-profiles.md) - shares `runner/netns.py`, `runner/transport.py`, `runner/voice/network.py`, and `moq-relay` launch helpers
