# [S] Add MoQ JS QMux WebSocket playback arm

## Goal

Add a thin receiver-impaired Epoch 2 playback arm (`moq-js-ws`) exercising
`@moq/watch` over the stock QMux WebSocket/TCP fallback path against
`moq-relay` under `clean`, `av-bloat`, and `cellular-step` on Linux `tc netem`,
with H.264 + Opus parity, runtime-observed `adapter.json`, and kernel-verified
TCP hop anti-bypass.

## Plan

Decided 2026-12-27 (maintainer, `/quest-import` for
[moq-dev/bench#228](https://github.com/moq-dev/bench/issues/228)):

- ✅ Split the QMux WebSocket playback arm into its own `[S]` quest in
  `quest/m4/` gated on
  [Epoch 2 TCP playback and anti-bypass plumbing](/quest/m4/epoch-2-tcp-playback-plumbing.md),
  reusing `adapters/moq-js-relay/` rather than duplicating the JS page/driver
  stack (rejected: fold into Epoch 1; bundle into a monolithic `[L]` quest).

Implementation steps:

- **Register the `moq-js-ws` row in the staged Epoch 2 matrix** in
  `runner/matrix.py` and `publish/catalog.json` (and `publish/synthetic.py`),
  leaving the active Epoch 1 default matrix unchanged until cutover:
  - Transport `"websocket-tcp"`, receiver-only playback topology, components
    `("moq", "moq-relay", "chromium")`, browser canvas presentation, scoped to
    `clean`, `av-bloat`, and `cellular-step` in receiver mode (`mode =
    "receiver"`).
- **Reuse `adapters/moq-js-relay/` with stock QMux WebSocket config**
  (`AGENTS.md` Rules 1, 3, 8):
  - Parameterize `adapters/moq-js-relay/{page.js,driver.mjs,browser.py}` (and
    add a thin `adapters/moq-js-ws/run` entrypoint sharing `.tmp/moq-js-relay`)
    so the impaired receiver browser enables QMux WebSocket fallback
    (`websocket: { enabled: true }`) and disables WebTransport via shipped
    `@moq/net` options, while keeping the existing `moq-js-relay` WebTransport
    path unchanged (`websocket: { enabled: false }`).
  - Do not monkey-patch `globalThis.WebTransport` or add custom pacing,
    reconnect loops, or jitter buffers (`AGENTS.md` Rule 8). If shipped
    `@moq/net` cannot explicitly disable WebTransport without monkey-patching
    or `moq-relay` cannot expose QMux WebSocket over the veth / report
    accepted WebSocket peer sockets in `/sessions`, fail loud and file an
    upstream issue in `moq-dev/moq` instead of working around it in `bench`.
  - Keep the peer-side publisher (`@moq/publish` over loopback to `moq-relay`)
    emitting the identical 3-rung H.264 (`low`, `mid`, `high` up to 1280×720)
    + Opus broadcast so receiver-side adaptation is apples-to-apples with
    `moq-js-relay`.
  - Verify how stock `moq-relay` exposes QMux WebSocket to Chromium across the
    veth (`ws://` via `--web-http-listen` bound to `10.231.0.2:0` or stock TLS
    config without custom proxies).
- **Runtime evidence & anti-bypass verification** (`AGENTS.md` Rules 2–4):
  - Read `connection.transport.peek()` at runtime and fail loud unless it
    reports WebSocket (`"websocket"` mapped to manifest `transport =
    "websocket-tcp"`), never hardcoding the transport string.
  - Pair the Chromium socket in `/proc/net/tcp` against `moq-relay`'s live
    accepted peer address (`10.231.0.1:<port>` → `10.231.0.2:<port>`) and
    enforce CDP `watchDials` rejection of any `WebTransport` or off-endpoint
    connection.
  - Record `encoded_bytes.down` from `moq-relay`'s Prometheus egress counter
    (`adapters/moq_relay.py`), `ladder.catalog_renditions` /
    `ladder.active_renditions`, pinned `moq` / `moq-relay` / `chromium`
    versions, and canvas/AudioWorklet presentation evidence.
- **Tests & live verification**:
  - Add unit tests covering `moq-js-ws` manifest/evidence validation and
    WebTransport-rejection guards, plus a live Linux `tc netem` test covering
    `clean` (passing all Clean integrity gates) and an impaired receiver run
    (`av-bloat` or `cellular-step`).
  - Register `adapters/moq-js-ws/**` in `quest.toml` (`test_cache.py`) and
    run `just check` and `just ci`.

## Required

- [Epoch 2 TCP playback and anti-bypass plumbing](/quest/m4/epoch-2-tcp-playback-plumbing.md) - provides Epoch 2 profiles, `websocket-tcp` transport, receiver-only playback topology, and `/proc/net/tcp` anti-bypass verification

## Hosts

- linux - two-netns netem capture and `/proc/net/tcp` hop verification run on Linux

## Related

- [moq-dev/bench#228](https://github.com/moq-dev/bench/issues/228) - parent issue tracking Epoch 2 HLS, QMux WebSocket, and JS bundle-size additions
- [Verify Epoch 2 HLS, QMux WebSocket, and JS bundle-size reports](/quest/m4/verify-epoch-2-hls-ws-and-bundle.md) - end-to-end Epoch 2 rehearsal closing `#228`
