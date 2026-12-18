# [M] Voice AI WebSocket TCP (ws-opus and ws-pcm16) adapters over Linux netem

## Goal

Implement both **`ws-opus`** (32 kbps Opus over WebSocket/TCP for equal-bitrate
transport physics comparison) and **`ws-pcm16`** (24 kHz mono PCM16 = 384 kbps
matching OpenAI Realtime's wire format) Voice AI adapters
(`adapters/voice-websocket-tcp/`), impaired honestly at the IP/packet layer via
the orchestrator's Linux `netem`/netns harness (real kernel TCP congestion
control, SACK/RACK, RTO backoff, queue tail-drop, and netns IP-rebind TCP
disconnect), emitting runtime-observed `adapter.json`.

## Plan

Decided 2026-12-18 (maintainer, `/quest-import` on
[moq-dev/bench#9](https://github.com/moq-dev/bench/issues/9)): ✅ WebSocket TCP
payload rows include both `ws-opus` (32 kbps, equal-bitrate transport physics
comparison) and `ws-pcm16` (24 kHz mono = 384 kbps, OpenAI Realtime wire
format) impaired honestly at the IP/packet layer via Linux `netem`/netns
(rejected: `ws-opus` only; `ws-pcm16` only; userspace split-TCP proxy).

Implementation steps:

- **Two explicit wire-format rows (`adapters/voice-websocket-tcp/`):**
  - `ws-opus`: encodes 48 kHz PCM to 32 kbps Opus frames over binary WebSocket
    messages so head-of-line blocking, TCP RTO backoff, and tail-drop behavior
    compare directly against 32 kbps MoQ/WebRTC Opus rows.
  - `ws-pcm16`: streams raw 24 kHz mono signed 16-bit PCM (384 kbps) over
    WebSocket matching OpenAI Realtime's wire format, resampling cleanly
    to/from the 48 kHz black-box WAV boundary at the adapter edge.
- **Packet-level Linux `netem`/netns execution:**
  - Bind caller and agent sockets across the orchestrator's isolated
    `unshare -Urn` veth pair shaped by `tc netem` / `tbf` (never a userspace
    split-TCP proxy).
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

- [Voice AI anti-tamper orchestrator, impairment profiles, and Linux netem harness](/quest/m2/voice-harness/orchestrator.md) - Voice AI adapter CLI contract, Linux `netem`/netns anti-bypass harness, and `profiles/voice-epoch-1/`

## Related

- [moq-dev/bench#9](https://github.com/moq-dev/bench/issues/9) - parent Voice AI harness and contender matrix issue
