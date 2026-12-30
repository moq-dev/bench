# [M] Epoch 2 TCP playback and anti-bypass plumbing

## Goal

Stage Epoch 2 (`profiles/epoch-2/` and Epoch 2 site schema support) without
altering or unseating the active Epoch 1 matrix or monthly cron, and extend the
A/V runner, transport verifier, presentation checker, and Chromium driver to
support receiver-only playback topologies and TCP transports (`websocket-tcp`,
`hls-tcp`, `ll-hls-tcp`) backed by `runner/netns.py`'s runner-owned TCP hop
anti-bypass verification, CDP transport-fallback guards, and reviewed
steady-state/drain windows.

## Plan

Decided 2026-12-27 (maintainer, `/quest-import` for
[moq-dev/bench#228](https://github.com/moq-dev/bench/issues/228)):

- ✅ Plan `#228` now as Epoch 2 quests under `quest/m4/` gated on the A/V
  Epoch 1 launch (now published) so Epoch 1 profiles, schemas, and the
  pre-launch site remain frozen until first publication (rejected: leave
  unplanned until post-launch; brainstorm Epoch 2 first; drop `#228`).
- ✅ Split `#228` into independently landable `[S]`/`[M]` quests under
  `quest/m4/` (plumbing, QMux WebSocket arm, LL-HLS + classic HLS arms,
  independent JS bundle-size comparison, and end-to-end verification) rather
  than adding to Epoch 1 or keeping one monolithic `[L]` quest (rejected: add
  to Epoch 1 now; close as out of scope; single `[L]` quest).

Decided 2026-12-28 (maintainer, `/quest-plan`):

- ✅ Reuse `/quest/m4/runner-owned-netns-anti-bypass.md` for kernel-verified
  TCP socket/hop anti-bypass inside `runner/netns.py` instead of adding
  adapter-side `/proc/net/tcp` parsing to `adapters/chromium/driver.mjs`,
  keeping only CDP `watchDials` transport-fallback checks in the browser driver
  (rejected: keep `/proc/net/tcp` parsing inside `driver.mjs`).

Implementation steps:

- **Stage `profiles/epoch-2/` while keeping Epoch 1 active until cutover**
  (`AGENTS.md` Rule 6):
  - Copy `profiles/epoch-1/policy.toml` and `profiles/epoch-1/scenarios.toml`
    to `profiles/epoch-2/` and register Epoch 2 as `staged` in
    `profiles/av/epochs.toml` (keeping `active = 1` so the live monthly A/V
    cron in `.github/workflows/bench.yml` continues publishing Epoch 1 runs and
    cannot publish or lock an incomplete `runs/2/...` run before the new
    playback arms land).
  - Use the `--epoch 2` staged selector from
    [Extend the declarative metric and epoch registry to A/V](/quest/m4/av-metric-registry.md)
    for unit tests, live adapter tests, and local rehearsals until
    [Verify Epoch 2 HLS, QMux WebSocket, and JS bundle-size reports](/quest/m4/verify-epoch-2-hls-ws-and-bundle.md)
    flips `active = 2` in `profiles/av/epochs.toml`.
  - Review `warmup_s`, `duration_s` (`clean`, `av-bloat`, `cellular-step`), and
    role drain limits (`BIND_MS` in `runner/netns.py`, browser `TAIL_MS`) in
    `profiles/epoch-2/` for classic HLS steady-state startup and post-drop
    recovery/drain windows. Keep `warmup_s` hidden from adapters and keep Clean
    gates objective capture integrity only (`AGENTS.md` Rule 4); any Epoch 2
    window adjustment must apply uniformly across all Epoch 2 rows, never as an
    HLS-only exception.
  - Wire `round_wait = epoch >= 2` into `grader/grade.py:104` when invoking
    `grader/audio.py:align()` (consuming
    [Fix exact 2 ms wait rounding in grader/audio.py:unbroken() for new epochs](/quest/m3/fix-audio-unbroken-rounding.md))
    so staged A/V Epoch 2 adopts nanosecond-rounded `unbroken()` while active
    immutable A/V Epoch 1 stays on the fail-safe `round_wait=False` default.
  - Update `site/src/lib/data.ts` (`KNOWN.av`) to accept both retained Epoch 1
    runs (`1: [14]`) and the planned Epoch 2 schema version without breaking
    Epoch 1 parsing (`contention_reruns` and metric pairing checks). Update
    `publish/run.py`, `publish/synthetic.py`, `publish/catalog.json`, and
    `quest.toml` test paths so `test_cache.py`, `publish`, and `site` tests
    pass cleanly for both active Epoch 1 and staged Epoch 2 fixtures.
- **Add receiver-only playback topology and TCP transport kinds** in
  `runner/matrix.py`, `runner/transport.py`, `runner/netns.py`,
  `runner/simulcast.py`, and `runner/presentation.py`:
  - Extend `Row.transport` in `runner/matrix.py` with `"websocket-tcp"`,
    `"hls-tcp"`, and `"ll-hls-tcp"`.
  - Add a receiver-only playback topology (e.g. `"playback-relay"`) whose
    `Row.modes(scenario)` returns `("receiver",)` on every supported scenario
    (including `clean`, so the impaired browser is always the receiver across
    the veth) and allow rows to scope their supported scenarios (starting with
    `clean`, `av-bloat`, and `cellular-step` for the Epoch 2 playback arms,
    avoiding matrix bloat per `VISION.md`).
  - Update `netns.verify_server()` in `runner/netns.py` so the playback
    topology requires a positive peer `server_pid` (just like `relay` and
    `sfu`).
  - Update `simulcast.verify()` in `runner/simulcast.py` so receiver-only
    playback rows validate the 3-rung H.264 ladder (`catalog_renditions`
    ascending to `1280x720` and active peer `active_renditions`, with 720p
    active on Clean).
  - Replace the `canvas=ROWS[cell.adapter].transport == "webtransport"`
    heuristic in `runner/presentation.py` with an explicit `Row` presentation
    attribute so both `@moq/watch` canvas capture (`webtransport`,
    `websocket-tcp`) and MSE `<video>` or canvas HLS capture are validated
    explicitly against the reference 60 Hz / 30 ms device.
- **Wire runner-owned TCP socket hop anti-bypass and CDP transport guards**
  (`AGENTS.md` Rules 2–3):
  - In `runner/transport.py` (`verify()`), require runner-observed TCP tuples
    (`hop.local` on `10.231.0.1:<port>` → `hop.remote` on `10.231.0.2:<port>`)
    from `runner/netns.py` for all TCP transports (`websocket-tcp`, `hls-tcp`,
    `ll-hls-tcp`), rejecting missing local ports (unlike the `webtransport`
    exception) and enforcing the existing `2 * crossed >= encoded_bytes.down`
    byte floor and bidirectional veth traffic checks.
  - Extend `adapters/chromium/driver.mjs` with transport-aware CDP network
    watching (`watchDials`)—without adding adapter-side `/proc/net/tcp`
    parsing:
    - `webtransport`: preserve strict rejection of `Network.webSocketCreated`
      and off-endpoint dials.
    - `websocket-tcp`: require `Network.webSocketCreated` to `endpoint` and
      fail loud on any `Network.webTransportCreated` or off-endpoint dial.
    - `hls-tcp` / `ll-hls-tcp`: verify playlist and media fetches target
      `endpoint` only and fail loud on off-endpoint requests, WebTransport, or
      unexpected WebSockets.
- **Unit tests & validation**:
  - Add unit tests in `runner/test_runner.py`, `runner/test_simulcast.py`,
    `adapters/chromium/driver.test.mjs`, `publish/test_publish.py`, and
    `site/test/` covering Epoch 2 parsing alongside retained Epoch 1 runs,
    receiver-only mode selection, TCP hop verification (including missing local
    port, wrong peer IP, mismatched server-accepted sockets, and unexpected
    transport fallback rejections), and presentation checks.
  - Run `just check` and `just ci`.

## Required

- [Extend the declarative metric and epoch registry to A/V](/quest/m4/av-metric-registry.md) - provides `profiles/av/epochs.toml` and the `--epoch` staged Epoch 2 selector
- [Move L3/L4 socket anti-bypass into runner/netns.py](/quest/m4/runner-owned-netns-anti-bypass.md) - provides runner-owned TCP/UDP namespace socket anti-bypass so `driver.mjs` needs no `/proc/net/tcp` parser
- [Fix exact 2 ms wait rounding in grader/audio.py:unbroken() for new epochs](/quest/m3/fix-audio-unbroken-rounding.md) - introduces the `round_wait` option enabled here on `audio.align()` for staged A/V Epoch 2

## Hosts

- linux - two-netns netem runner and TCP anti-bypass tests run on Linux

## Related

- [moq-dev/bench#228](https://github.com/moq-dev/bench/issues/228) - parent issue tracking Epoch 2 HLS, QMux WebSocket, and JS bundle-size additions
- [Unify duplicated A/V and Voice netns supervision and evidence plumbing](/quest/m4/unify-av-voice-supervision.md) - parallel `runner/netns.py` supervision deduplication split off the Epoch 2 critical path
- [Add MoQ JS QMux WebSocket playback arm](/quest/m4/moq-js-qmux-websocket-arm.md) - downstream consumer of `websocket-tcp` and receiver-only playback plumbing
- [Add LL-HLS and classic HLS playback arms](/quest/m4/hls-and-ll-hls-arms.md) - downstream consumer of `hls-tcp` / `ll-hls-tcp` and receiver-only playback plumbing
