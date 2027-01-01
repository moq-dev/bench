# [M] Fix Voice adapter Epoch 4 rebind/outage, AEC overlap, and room.py IPC bugs

## Goal

Fix five verified correctness bugs across the Voice adapters and shared AEC
room daemon (`voice-webrtc-livekit`, `voice-moq-native`, `voice-moq-js`,
`adapters/chromium/room.py`, `voice-webrtc-pion`, and `voice-webrtc-chrome`),
and close the unit and offline-rebind test gaps that allowed them to ship.

## Plan

Decided 2026-12-31 (orchestrator, `/quest-plan` from repo-wide read-only bug
hunt):

- ✅ Hold these Voice adapter and `room.py` fixes behind
  `/quest/m3/verify-voice-epoch-4.md` (`## Required`) so they respect the
  active Voice Epoch 4 cutover freeze and do not invalidate PR `#339`'s
  completed rehearsal or delay the Jan 2 cutover (`AGENTS.md` Engineering
  Discipline: unblock launches fast), while still landing ahead of Voice
  Epoch 5 and upstream migration testing (rejected: blocking Epoch 4 cutover
  for a fresh rehearsal; deferring until `voice-moq-native` retirement).
- ✅ Decided 2027-01-01 (maintainer, `/quest-plan` vision backlog audit): order
  this quest after
  [Prune Voice Epoch 3 adapter compat branches and staged test chains](/quest/m3/prune-voice-epoch-3-compat.md)
  (`## Required`) so it lands cleanly on the pruned Epoch 4+ Voice adapters
  without adding throwaway `epoch >= 4` / pre-Epoch-4 fallback branches that
  would immediately be deleted.
- ✅ Keep `adapters/voice-moq-js/agent.ts` fixes surgical and avoid redesigning
  its WebCodecs/libav loop, which belongs to
  `/quest/m8/simplify-voice-moq-js-agent-headless.md`.

Implementation steps:

- **`adapters/voice-webrtc-livekit/` clock and `/route` bugs**:
  - In `adapters/voice-webrtc-livekit/page.mjs:58-61`, compute
    `interrupted ??= performance.timeOrigin + performance.now() + shift` (or
    store `offset` directly, matching `voice-webrtc-chrome/peer.js:7,42`) so
    `rebind_detected_monotonic_ms` is not off by `-performance.timeOrigin`
    (`~-1.7e12 ms`) when `SignalReconnecting` or `Reconnecting` fires.
  - In `adapters/voice-webrtc-livekit/session.mjs:77`, return
    `peerHistory(server.logs).at(-1)?.split(':')[0] ?? null` so `/route` does
    not throw `TypeError` if queried before LiveKit logs an ICE pair.
- **`adapters/voice-moq-native/src/caller.rs` post-rebind hop bug**:
  - At lines `219-231`, query live `Link::read(&connection)` *before* falling
    back to the initial `OnceLock` `link.get()` (using `link.get()` only when
    the connection is offline), so a migrated Epoch 4+ connection reports its
    rebound address (`10.231.0.3`) and does not crash in
    `self::interface(old_ip)`.
- **`adapters/voice-moq-js/` AEC overlap timeout, atomic result, and resource
  leaks**:
  - In `adapters/voice-moq-js/agent.ts:238-245`, guard the recovery `timeout`
    with `!config.overlap` (matching `hangup` at line `248` and `page.js:274`)
    so AEC overlap calls cannot abort mid-reply, discard `speaking`, and emit
    `encoder_backend: null` / `reply.bytes: 0`.
  - Delete the dead `signal("abort", ...)` write at `agent.ts:371`.
  - Write `config.result` atomically (temp file + rename) at `agent.ts:374,395`
    so a mid-write crash cannot leave a truncated file that masks a non-zero
    exit in `adapters/voice-moq-js/run:81`.
  - Close every `AudioData` created in `agent.ts:189-198` after
    `encoder.encode(...)` and close the temporary `AudioContext` in
    `adapters/voice-moq-js/page.js:57`.
- **`adapters/chromium/room.py` buffered-command and mic-open races**:
  - In `adapters/chromium/room.py:130-132`, replace `select.select([sys.stdin])`
    + buffered `sys.stdin.readline()` with unbuffered `os.read(0, ...)` line
    framing so pipelined commands (`interrupt\nstop\n`) arriving in one 10 ms
    tick cannot strand the second command in Python's `TextIOWrapper` buffer.
    LiveKit currently awaits the `interrupt` reply before calling `stopRoom`
    (`adapters/voice-webrtc-livekit/session.mjs:120-123,145-147`), so this is a
    buffered-command race for concurrent or other callers, not a claim that
    that LiveKit sequence deadlocks.
  - In `adapters/chromium/room.py:105-111`, catch `BlockingIOError` on the
    `os.read(microphone, 1 << 16)` drain fallback when PulseAudio drains the
    pipe concurrently as Chromium opens the microphone.
  - In `adapters/chromium/driver.mjs:57-77` (and `voice-moq-js/caller.mjs:40`),
    wire unexpected `room.py` exit into `fail(...)` so mid-call room crashes
    surface immediately instead of hanging until `stopRoom()`.
- **`adapters/voice-webrtc-pion` and `adapters/voice-webrtc-chrome` Epoch 4
  offline-rebind handling**:
  - In `adapters/voice-webrtc-pion/peer.go:118-120` and `main.go:435-465,546-563,674-678`,
    bound the TCP connect timeout on `c.post` HTTP signaling (and make the
    agent's `/restart` handler tolerate an aborted/disconnected caller request
    during Epoch 4+ outage teardown instead of calling `p.fail`), avoid holding
    `restartMu` across an unbounded TCP SYN stall, and treat post-rebind
    `PeerConnectionStateFailed` / `/restart` signaling failures as a gradable
    Epoch 4+ outage instead of calling `log.Fatal` while preserving the
    in-flight restart guard once the agent has accepted the connection.
  - In `adapters/voice-webrtc-chrome/peer.js:169-207` and `session.mjs:47-57`,
    bound TCP connect on `exchange('/restart', offer)` and make the agent's
    `/restart` handler tolerate a caller abort/disconnect during outage
    teardown (instead of throwing in `request.toArray()` -> `fail(error)`) so
    a dead post-rebind path never hangs ~127 s on TCP SYN timeout or kills the
    agent mid-outage. Trace the caller timeout through `peer.js`'s
    `await exchanging`/`exchange('/restart', offer)` path and test both
    timeout-before-connect and abort-after-agent-accept: a failed or timed-out
    `/restart` must not reach `reportError` or reject the caller's outage
    completion; the caller must finish with `outage = true` and publish its
    outage evidence so genuine outages remain gradable.
- **Unit and live tests**:
  - Add unit tests for `adapters/voice-webrtc-livekit/` (`SignalReconnecting` /
    `Reconnecting` monotonic clock shift and empty `/route` history),
    `adapters/chromium/room.py` live `run()` loop (pipelined `interrupt`+`stop`,
    non-blocking mic drain `BlockingIOError`, VAD trigger),
    `adapters/voice-moq-js/agent.ts` Epoch 4 overlap vs outage state machine,
    and `adapters/voice-webrtc-pion/` Go unit tests (WAV framing and Epoch 4
    outage handling, including caller abort after the agent accepts `/restart`).
  - Add Epoch 4 offline-rebind (`100%` post-rotation loss, matching
    `MoqJsStagedRebindOffline`) live tests for `voice-webrtc-pion` and
    `voice-webrtc-chrome`, plus an abort-after-accept test verifying the agent
    does not crash when the caller hits the recovery deadline mid-`/restart`.
- Run `just check` and `just ci`.

## Required

- [Verify and cut over to Voice Epoch 4](/quest/m3/verify-voice-epoch-4.md) - respects the active Voice Epoch 4 cutover freeze before editing Voice adapters and `room.py`
- [Prune Voice Epoch 3 adapter compat branches and staged test chains](/quest/m3/prune-voice-epoch-3-compat.md) - deletes pre-Epoch-4 adapter branches first so these fixes land cleanly without throwaway compat conditionals

## Hosts

- linux - live Voice Epoch 4 offline-rebind and PulseAudio `room.py` tests run on Linux

## Related

- [Simplify adapters/voice-moq-js/agent.ts onto headless Node/Bun @moq audio API](/quest/m8/simplify-voice-moq-js-agent-headless.md) - upstream-blocked follow-up replacement for `agent.ts`
- [Retire adapters/voice-moq-native into stock moq CLI and drop Cargo from flake.nix](/quest/m8/retire-voice-moq-native-crate.md) - upstream-blocked follow-up retirement for `voice-moq-native`
