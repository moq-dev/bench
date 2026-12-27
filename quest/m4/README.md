# m4: Epoch 2 playback arms and consumer JS bundle size

## Goal

Extend `moq-dev/bench` into Epoch 2 (`profiles/epoch-2/`) after the first
public Epoch 1 launch (`2027-01-05`) with receiver-side playback arms—MoQ JS
over QMux WebSocket fallback, LL-HLS (`hls.js`), and classic HLS (`hls.js`)—on
the uniform Linux `tc netem` harness (`clean`, `av-bloat`, `cellular-step`),
plus a deterministic static minified/gzip/Brotli consumer JS bundle-size
comparison (`@moq/net`, `@moq/watch`, `@moq/publish`, `hls.js`,
`livekit-client`).

## Plan

Per `VISION.md` (Epoch 2+) and `AGENTS.md` Rule 6, Epoch 1 profiles, schemas,
and the pre-launch site remain frozen until
[Publish the first A/V run and launch bench.moq.dev](/quest/m1/site-and-schedule.md)
completes. Because milestone folders do not gate their children, every root
quest in `m4` declares `## Required` on `/quest/m1/site-and-schedule.md`
directly (or transitively through
[Epoch 2 TCP playback and anti-bypass plumbing](/quest/m4/epoch-2-tcp-playback-plumbing.md))
so nothing in `m4` is ready before first publication.

Every quest in `m4` preserves `AGENTS.md` Rules 1–8: H.264 + Opus parity with
no custom adapter rate control, verified Linux two-netns `tc netem` TCP socket
anti-bypass and byte floors, runtime-observed `adapter.json`, Clean capture
integrity gates, immutable Epoch 1 retention alongside Epoch 2, and neutral
reporting without subjective verdicts.
