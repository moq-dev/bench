# [M] Add WHEP playback arm in staged A/V Epoch 3

## Goal

Add a receiver-impaired WHEP (`whep-webrtc`, standard HTTP-signaled WebRTC
egress) playback arm in staged A/V Epoch 3 (`profiles/epoch-3/`) comparing
stock Chromium WebRTC WHEP playback directly against MoQ (`moq-js-relay`,
`moq-js-ws`), LL-HLS (`hls-ll`), classic HLS (`hls-classic`), and WebRTC SFUs
over `tc netem` (`clean`, `av-bloat`, `cellular-step`, `tcp-bloat`), closing
the WHEP gap in `VISION.md` North-Star Bets #1 and #3.

## Plan

Decided 2027-01-01 (maintainer, `/quest-plan` vision backlog audit):

- ✅ Stage WHEP in A/V Epoch 3 (`m10`) rather than holding Epoch 2 (`m4`, scope
  frozen), reusing the receiver-only `playback-relay` topology, shared
  Chromium capture harness (`adapters/chromium/`), and kernel-verified ICE/veth
  anti-bypass checks already proven for SFU and playback arms.
- ✅ Use a single stock, Nix-pinned open-source WHEP egress server feeding
  standard Chromium `RTCPeerConnection` over HTTP `POST` SDP exchange
  (evaluating stock `moq` built-in WHEP egress vs. pinned MediaMTX at
  implementation time; pick whichever ships H.264 + Opus parity, 3-rung
  simulcast/ABR ladder, and clean runtime egress byte/ICE telemetry without
  Rule 8 hacks—filing upstream telemetry gaps rather than scraping logs).

Implementation steps:

- **Register `whep-webrtc` in staged A/V Epoch 3 (`runner/matrix.py`,
  `publish/catalog.json`, `publish/synthetic.py`)**:
  - Transport `"webrtc-udp"`, topology `"playback-relay"` (receiver mode only),
    `can_floor_min=True`, `can_cap_max=False`, `can_decoupled=True` (matching
    Chromium WebRTC `jitterBufferTarget` floor semantics on `av-bloat` sweeps),
    browser presentation, scoped to `clean`, `av-bloat` (plus supported sweeps),
    `cellular-step`, and `tcp-bloat`.
  - Keep active Epoch 1 and Epoch 2 matrices completely unchanged.
- **Implement thin `adapters/whep-webrtc/` harness (`AGENTS.md` Rules 1–4, 8)**:
  - In `peer` netns: ingest the identical stamped H.264 + Opus stream into the
    pinned WHEP origin bound to `10.231.0.2:<port>`.
  - In `impaired` netns: perform standard WHEP HTTP `POST` SDP offer/answer
    exchange from Chromium across the impaired `veth` (or control plane with
    ICE media strictly over `10.231.0.1 <-> 10.231.0.2`), capture decoded
    frames and speaker audio via `adapters/chromium/`, and collect runtime
    `adapter.json` from live WebRTC stats (`ice_pair`, `video_codec: "h264"`,
    `audio_codec: "opus"`, `encoder`, `decoder`, `h264_profile`,
    `encoded_bytes.down`, `latency_budget`, `versions`, `server_pid`).
  - Fail closed on hardware codecs, non-H.264/Opus fallback, or missing egress
    byte accounting (`AGENTS.md` Rules 2–3).
- **Tests & live verification**:
  - Add unit tests covering WHEP SDP/ICE manifest parsing and codec-parity
    rejection, plus live Linux `tc netem` tests on `clean` (passing Clean
    gates) and `av-bloat` / `tcp-bloat`.
  - Register adapter paths and tests in `quest.toml` (`test_cache.py`) and run
    `just check` and `just ci`.

## Required

- [Add deterministic real-world packet-trace replay engine in runner/netns.py](/quest/m10/deterministic-packet-trace-replay.md) - creates the staged `profiles/epoch-3/` scaffold and carries Epoch 2 playback rows (`moq-js-ws`, `hls-ll`, `hls-classic`) forward via `registry.SELECTED.number >= 2`

## Hosts

- linux - live two-netns Chromium WHEP and ICE/netem verification run on Linux

## Related

- [Add LL-HLS and classic HLS playback arms](/quest/m4/hls-and-ll-hls-arms.md) - sibling receiver-only playback arms sharing the `playback-relay` topology
- [Spike deterministic 1-to-many relay fan-out and scaling harness](/quest/m9/spike-fanout-scaling-harness.md) - WHEP is also a target contender for 1-to-many fan-out
