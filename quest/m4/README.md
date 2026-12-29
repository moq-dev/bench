# m4: A/V Epoch 2 — playback arms, latency-budget sweeps, TCP bufferbloat, and JS bundle size

## Goal

Extend `moq-dev/bench` into A/V Epoch 2 (`profiles/epoch-2/`) after the first
public Epoch 1 launch with:

- Receiver-side playback arms — MoQ JS over QMux WebSocket fallback
  (`moq-js-ws`), LL-HLS (`hls-ll`), and classic HLS (`hls-classic`) — plus a
  deterministic static minified/gzip/Brotli consumer JS bundle-size comparison
  (`@moq/net`, `@moq/watch`, `@moq/publish`, `hls.js`, `livekit-client`).
- Decoupled `(min, max)` bounded automatic playback delay for MoQ native and JS
  (via `moq#13803`) and a 3-tier latency-budget sweep on `av-bloat`
  (`interactive` max 250 ms, `game-stream` 200–1000 ms, `live-2s` 500–2000 ms),
  plotted together on `av-bloat`'s latency-vs-freeze frontier alongside WebRTC
  and HLS/LL-HLS.
- A shared runner-owned competing bulk TCP Cubic cross-traffic engine in
  `runner/netns.py` (with media-only `clsact` anti-bypass accounting) and the
  A/V `tcp-bloat` scenario (4 Mbps / 1 s FIFO queue).

## Plan

Per `VISION.md` (Epoch 2+) and `AGENTS.md` Rule 6, Epoch 1 profiles, schemas,
and the pre-launch site remain frozen until
[Publish the first A/V run and launch bench.moq.dev](/quest/m1/site-and-schedule.md)
completes. Because milestone folders do not gate their children, every root
quest in `m4` declares `## Required` on `/quest/m1/site-and-schedule.md`
directly (or transitively through `m4` plumbing quests) so nothing in `m4` is
ready before first publication. All A/V Epoch 2 additions cut over together in
one unified rehearsal and `active = 2` flip via
[Verify Epoch 2 HLS, QMux WebSocket, latency budgets, and TCP bufferbloat](/quest/m4/verify-epoch-2-hls-ws-and-bundle.md).

Every quest in `m4` preserves `AGENTS.md` Rules 1–8: H.264 + Opus parity with
no custom adapter rate control, verified Linux two-netns `tc netem` TCP/UDP
anti-bypass and media-only byte floors, runtime-observed `adapter.json`, Clean
capture integrity gates, immutable Epoch 1 retention alongside Epoch 2, and
neutral reporting without subjective verdicts.
