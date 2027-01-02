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
  `runner/cross_traffic.py` (with media-only `clsact` anti-bypass accounting) and the
  A/V `tcp-bloat` scenario (4 Mbps / 1 s FIFO queue).

## Plan

Per `VISION.md` (Epoch 2+) and `AGENTS.md` Rule 6, published A/V Epoch 1
profiles and schemas remain immutable while all A/V Epoch 2 additions stage in
`profiles/epoch-2/` and cut over together in one unified rehearsal and
`active = 2` flip via
[Verify Epoch 2 HLS, QMux WebSocket, latency budgets, and TCP bufferbloat](/quest/m4/verify-epoch-2-hls-ws-and-bundle.md).

**Epoch 2 scope is frozen** (decided 2027-01-01, maintainer; *Tears of Steel*
clip override landed in `#362`, schema `16`): keep the unified
cutover for already-landed `tears-of-steel` (`profiles/epoch-2/policy.toml`,
schema `16`), `moq-js-ws` + `tcp-bloat` + `bundle-sizes.json`,
`hls-and-ll-hls-arms` (`moq#15050`), `av-epoch-2-latency-budget-sweeps`
(`moq#15051`), the Epoch 2 alignment fix, and
[Add per-phase dynamic metrics for stepped A/V scenarios in Epoch 2](/quest/m4/av-epoch-2-phase-metrics-and-recovery.md)
(PR `#353`, wired into `verify-epoch-2-hls-ws-and-bundle.md` `## Required`);
do not stack further features onto Epoch 2—defer new A/V capabilities (tracked
in `VISION.md`) to a future A/V Epoch 3 once Epoch 2 ships promptly
after `#15050` and `#15051` close (`VISION.md`: *"No pre-launch perfectionism or
held launches"*).

Every quest in `m4` preserves `AGENTS.md` Rules 1–8: H.264 + Opus parity with
no custom adapter rate control, verified Linux two-netns `tc netem` TCP/UDP
anti-bypass and media-only byte floors, runtime-observed `adapter.json`, Clean
capture integrity gates, immutable Epoch 1 retention alongside Epoch 2, and
neutral reporting without subjective verdicts.
