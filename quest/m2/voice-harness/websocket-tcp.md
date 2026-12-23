# [M] Voice AI WebSocket TCP (ws-opus and ws-pcm16) adapters over Linux netem

## Goal

Implement both **`ws-opus`** (32 kbps Opus over WebSocket/TCP for equal-bitrate
transport physics comparison) and **`ws-pcm16`** (uncompressed 24 kHz mono
PCM16 at 384 kbps raw binary frames — same 24 kHz PCM16 audio sample format as
OpenAI Realtime without base64 JSON event framing overhead) Voice AI adapters
(`adapters/voice-websocket-tcp/`), impaired honestly at the IP/packet layer via
the orchestrator's Linux `netem`/netns harness (real kernel TCP congestion
control, SACK/RACK, RTO backoff, queue tail-drop, and netns IP-rebind TCP
disconnect), emitting runtime-observed `adapter.json`.

## Plan

Decided 2026-12-18 (maintainer, `/quest-import` on
[moq-dev/bench#9](https://github.com/moq-dev/bench/issues/9)): ✅ WebSocket TCP
payload rows include both `ws-opus` (32 kbps, equal-bitrate transport physics
comparison) and `ws-pcm16` (24 kHz mono = 384 kbps uncompressed raw binary
PCM16, conservative vs base64 JSON framing) impaired honestly at the IP/packet
layer via Linux `netem`/netns (rejected: `ws-opus` only; `ws-pcm16` only;
userspace split-TCP proxy).

Implementation steps:

- **Two explicit wire-format rows (`adapters/voice-websocket-tcp/`):**
  - `ws-opus`: encodes 48 kHz PCM to 32 kbps Opus frames over binary WebSocket
    messages so head-of-line blocking, TCP RTO backoff, and tail-drop behavior
    compare directly against 32 kbps MoQ/WebRTC Opus rows.
  - `ws-pcm16`: streams uncompressed 24 kHz mono signed 16-bit PCM (384 kbps
    raw binary WebSocket frames — matching OpenAI Realtime's 24 kHz mono PCM16
    sample format without base64 JSON event framing bloat, keeping the
    comparison conservative in WebSocket's favor), resampling cleanly to/from
    the 48 kHz black-box WAV boundary at the adapter edge.
- **Packet-level Linux `netem`/netns execution:**
  - Bind caller and agent sockets in the orchestrator's **two separate network
    namespaces sharing one unprivileged user namespace**, connected by a `veth`
    pair shaped with `tc netem` / `tbf` (structurally preventing `lo` bypass
    and never using a userspace split-TCP proxy).
  - Exercise Voice AI Clean baseline, uplink burst/blackout sweeps, downlink
    TTS burst, mid-utterance netns IP-address rotation (genuine TCP disconnect
    and reconnect word loss), and cold connect (`20/80/200 ms` RTT TCP + TLS +
    WebSocket upgrade).
- **Runtime manifest & verification:**
  - Emit `adapter.json` from live runtime connection state (selected payload
    mode `ws-opus` or `ws-pcm16`, TLS/TCP endpoint, veth interface, observed
    wire bitrate, runtime versions, bytes sent/received).
  - Verify Clean baseline gates and unified `impairment.report.json`
    `>= 50%` byte-floor anti-bypass verification on both rows.

## Hosts

- linux - requires orchestrator Linux `netem`/netns packet-level TCP impairment and netns IP rotation

## Required

- [Fix Voice AI grader fairness for Opus VOIP, WSOLA, AEC pre-speech echo, and 24 kHz downlink ViSQOL](/quest/m2/voice-grader/fair-voice-grader.md) - fixes the uniform Voice downlink perceptual scorer so lossless 24 kHz `ws-pcm16` clears the single row-blind Clean ViSQOL floor

## Related

- [moq-dev/bench#9](https://github.com/moq-dev/bench/issues/9) - parent Voice AI harness and contender matrix issue
