# [M] Voice Epoch 4: shipped-stack nat-rebind non-recovery with live netem coverage

## Goal

Stage fair, shipped-stack-only Voice Epoch 4 `nat-rebind` behavior
([moq-dev/bench#248](https://github.com/moq-dev/bench/issues/248)) across all 6
Voice adapters, `runner/fixtures/voice`, the Voice runner, grader, publisher,
and site—without altering active Voice Epoch 3, without hardcoding any runtime
manifest field (`AGENTS.md` Rule 3), and gated by live Linux `tc netem` Epoch 4
`nat-rebind` tests covering both migrating and non-migrating stacks.

## Plan

Decided 2026-12-29 (maintainer, `/quest-plan` 24-hour PR audit):

- ✅ Re-implement `#248` in its own dedicated `[M]` quest after reverting PR
  `#278`, explicitly fixing every adapter crash, Rule 3 violation, `--resume`
  bug, and `rebind_detected_ms` loss identified in the `#278` audit, and
  requiring real live Linux `tc netem` Epoch 4 `nat-rebind` tests before merge.

Decided 2026-12-30 (maintainer, `/quest-plan` 24-hour PR audit):

- ✅ Raise staged Voice Epoch 4 `recovery_timeout_ms` from `5000` to `8000` ms
  ([moq-dev/bench#312](https://github.com/moq-dev/bench/issues/312)) because live
  measurements show Chromium takes ~6.1 s to declare ICE `disconnected` plus
  ~0.3 s to restart, landing right on the 11.46 s (`6.46 s + 5.0 s`) deadline
  and making Chrome coin-flip between full reply and total outage per seed;
  `8000` ms gives Chrome ~3 s of headroom while staying ~6 s clear of LiveKit's
  ~15.3 s SDK reconnect (rejected: `15000` ms letting LiveKit recover at higher
  run cost; keep `5000` ms and accept Chrome coin-flipping on the deadline).

Implementation steps:

- **Stage `recovery_timeout_ms = 8000` in `profiles/voice-epoch-4/policy.toml`**
  and forward `--recovery-timeout-ms` alongside the canonical `--epoch` flag
  (forwarded by `runner/voice/network.py`) to Voice adapters
  and `runner/fixtures/voice` when `epoch >= 4`.
- **Update `AGENTS.md` Rule 2 and `runner/voice/README.md` for Voice Epoch 4**:
  - Update `AGENTS.md` Rule 2 and `runner/voice/README.md` to state that Voice
    Epoch 3 requires a positive live-flow transition count, while Voice Epoch 4
    permits a shipped stack to remain on the old address (`rebinds = 0`),
    preserves any genuinely observed `rebind_detected_ms` (or `null` when
    undetected), and grades the resulting outage.
- **Fix every Voice adapter cleanly for Epoch 4 `nat-rebind` (keeping Epoch 3
  unchanged)**:
  - Disable adapter-authored netlink/interface-change watchers and manual
    reconnect loops when `epoch >= 4` so each row tests its shipped stack's own
    migration behavior (`AGENTS.md` Rules 2, 8).
  - **`adapters/voice-moq-js/`** (`agent.ts`, `page.js`, `caller.mjs`, `run`):
    - On `heard.timed_out` / `!recovered`, handle zero encoded/decoded frames
      cleanly without calling `encoding()` or `decoding.name` when no frames
      were processed (reporting `null` or live-instantiated codec backend per
      runtime contract, never throwing `"no AudioEncoder.encode calls"` or
      `"no decode calls"`).
    - Guard catalog-timeout break in `agent.ts` before destructuring
      `const [id, rendition] = entry` and isolate `.close()` calls in `finally`.
    - In `adapters/voice-moq-js/run`, wait for `reply`/`abort` **inside** the
      browser context before `browser.kill()`, never after.
    - Sample real `speaker.output` before aborting (never emitting bogus
      `audio_output_ms: 0`), and only stamp `rebindDetected` after an initial
      session has connected (`sessions.length > 0`).
  - **`adapters/voice-webrtc-livekit/`** (`session.mjs`, `page.mjs`):
    - On non-recovery, run `await report(page, ...)` (`observe`) **before**
      calling `await post('/abort', ...)` so the agent does not tear down the
      LiveKit SFU while the caller is reading live WebRTC stats.
  - **`adapters/voice-webrtc-chrome/`** (`peer.js`, `manifest.py`, `session.mjs`):
    - Preserve `+ TAIL_MS` on Epoch 3. On Epoch 4 `!arrived`, cancel
      `recover()`, skip the extra ~10 s `peer_clip_ms + TAIL_MS` sleep, write a
      genuinely empty `downlink.wav`, and signal `'finish'` exactly once. Keep
      indentation uniform in `manifest.py`.
  - **`adapters/voice-websocket-tcp/`** (`caller.go`, `agent.go`, `main.go`):
    - Bound `c.send()` by the Epoch 4 recovery deadline and transition cleanly
      into recovery/flush on write error rather than failing non-zero or
      blocking past `recovery_timeout_ms` on `ws-pcm16`.
    - Omit `burst_origin_ms` (or report `null`) when `a.sent == 0` instead of
      emitting `0`, and preserve Epoch 3 cancellation errors.
  - **`adapters/voice-moq-native/`** (`caller.rs`, `agent.rs`, `main.rs`):
    - **Never hardcode `"decoder_backend": "moq-watch"`** (`AGENTS.md` Rule 3):
      report runtime-observed decoder backend or `null` when no reply arrived,
      aligned with `runner/voice/contract.py`'s non-recovery manifest contract.
    - Remove the caller/agent `recovery_timeout_ms` timeout race by coordinating non-recovery
      explicitly (or giving the caller margin over the agent's uplink timeout)
      so a late agent reply cannot split `encoded_bytes.down > 0` from an empty
      `downlink.wav`.
  - **`runner/fixtures/voice`**: accept `--epoch` and `--recovery-timeout-ms`
    and support simulating both migrated and non-recovered `nat-rebind` calls.
- **Fix runner, contract, grader, publisher, and site semantics**:
  - **Preserve genuine `rebind_detected_ms` when `rebinds == 0`**
    (`runner/voice/network.py`, `contract.py`, `impairment.py`): if a stack
    detected disconnect/rebind on the link without succeeding in migrating,
    record its utterance-relative `rebind_detected_ms` (never forcibly erasing
    it to `None` when `rebinds == 0`), and keep one unambiguous coordinate
    system (utterance-relative ms in published evidence, rejecting negative
    pre-utterance timestamps cleanly).
  - **Make `allow_nonrecovery` consistent across capture, `--resume`, and
    `publish`**:
    - Determine Epoch 4 `nat-rebind` non-recovery from persisted evidence
      (without relying on unpublished `metadata.json` so `--resume` `recheck()`
      works identically to `accept()` and `publish/voice.py`).
    - Enforce kernel `rebind_verified` and `rebind_ms` checks on ALL Epoch 4
      `nat-rebind` runs (whether `rebinds == 0` or `rebinds >= 1`), and grade
      non-recovery even if a dead socket buffered stray downlink bytes.
  - **Consistent `reply_seconds` floor division** (`grader/voice/score.py`):
    use `len(down_ref) // audio.STEP` (matching `score_downlink()`) for
    non-recovery empty downlink timelines.
  - **Clean Epoch-gated site rendering** (`publish/voice.py`,
    `site/src/pages/voice/[scenario]/[adapter].astro`):
    - Emit `rebind_ms` and `rebind_detected_ms` only for `epoch >= 4` (never
      displaying false `"Not recorded"` / `"Not detected"` on published Epoch 3
      runs).
    - Format float `rebind_ms` / `rebind_detected_ms` via the site's rounded
      duration formatter (`format()`), never raw `${ms / 1000} s`.
- **Live & unit validation**:
  - Add unit tests in `runner/test_voice.py`, `runner/test_voice_netem.py`,
    `grader/test_voice.py`, `publish/test_publish.py`, and
    `site/test/voice.test.ts` covering migrated, non-recovered, and `--resume`
    Epoch 4 `nat-rebind` cells plus unchanged Epoch 3 behavior.
  - Add **live Linux `tc netem` Epoch 4 `nat-rebind` tests** exercising both a
    stack whose shipped SDK migrates within the `8000 ms` recovery timeout
    (`voice-webrtc-chrome`) and stacks expected not to recover within the
    Epoch 4 deadline (`voice-webrtc-livekit`, whose ~15.3 s SDK reconnect
    exceeds `8000 ms`, plus non-migrating `voice-websocket-tcp`,
    `voice-moq-js`, and `voice-moq-native` — since `voice-moq-native`'s
    `Client::rebind` currently lives in its adapter address-polling loop, it is
    non-migrating on Epoch 4 until upstream `moq-dev/moq` ships built-in
    migration) end-to-end, including clean empty-downlink grading and contract
    validation.
  - Run `just check` and full `just ci` cleanly on Linux.


## Hosts

- linux - live two-netns `nat-rebind` tests across all 6 Voice adapters run on Linux

## Closes

- [moq-dev/bench#248](https://github.com/moq-dev/bench/issues/248)
- [moq-dev/bench#312](https://github.com/moq-dev/bench/issues/312)

## Related

- [Verify and cut over to Voice Epoch 4](/quest/m3/verify-voice-epoch-4.md) - rehearses and cuts over staged Voice Epoch 4
