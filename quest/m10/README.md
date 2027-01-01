# m10: A/V Epoch 3 — multi-content corpora, packet-trace replays, and WHEP

## Goal

Graduate the A/V benchmark beyond a single looped 10 s talking-head clip and
synthetic step profiles (`VISION.md` North-Star Bets #1 & #4) in staged A/V
Epoch 3 (`profiles/epoch-3/`): add deterministic multi-content corpora (native
60 fps high-motion gaming and sharp-text screen sharing), deterministic
real-world cellular/Wi-Fi packet-trace replays in `runner/netns.py`, and a
receiver-impaired WHEP playback arm alongside WebRTC, MoQ, QMux WS, LL-HLS,
and classic HLS.

## Plan

Every quest in `m10` stages cleanly in `profiles/epoch-3/` after A/V Epoch 2
cuts over via [Verify Epoch 2 HLS, QMux WebSocket, latency budgets, and TCP
bufferbloat](/quest/m4/verify-epoch-2-hls-ws-and-bundle.md), keeping published
A/V Epochs 1 and 2 immutable (`AGENTS.md` Rule 6) and all runs 100% offline,
deterministic, and kernel-verified (`AGENTS.md` Rules 1–8).
[Add deterministic real-world packet-trace replay engine in runner/netns.py](/quest/m10/deterministic-packet-trace-replay.md)
owns creating the staged `profiles/epoch-3/` scaffold (`staged = 3` in
`profiles/av/epochs.toml` and carrying Epoch 2 playback rows forward via
`registry.SELECTED.number >= 2`). A dedicated `verify-av-epoch-3.md` rehearsal,
`profiles/LOCK.json` update, and `active = 3` cutover quest will be planned
once the staged Epoch 3 implementation quests near completion.
