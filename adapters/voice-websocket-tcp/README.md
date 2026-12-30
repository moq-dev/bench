# Voice AI over WebSocket and TCP

One Go executable serves both rows of the [Voice runner](../../runner/voice/README.md).

| Row | Subprotocol | Binary message |
| --- | --- | --- |
| `ws-opus` | `voice.opus.48000` | One 20 ms Opus packet, 48 kHz mono, 32 kbps |
| `ws-pcm16` | `voice.pcm16.24000` | 20 ms of raw little-endian 24 kHz mono PCM16, 384 kbps |

Run from the repository root. The namespaces have no network, so the first
command also fetches modules. The runner builds the adapter before its first call.

```sh
quest gate nix develop --command go test -C adapters/voice-websocket-tcp ./...
quest gate nix develop --command python3 -m unittest discover -v -s adapters/voice-websocket-tcp
quest gate nix develop --command python3 -m runner.voice .tmp/smoke --adapter ws-opus --profile nat-rebind
```

## Session

The caller opens `wss://` from its veth address to the agent's. The stack is
stock `coder/websocket`, Go TLS 1.3 and kernel TCP, with no pacing, rate control
or frame dropping of its own. The agent rejects an upgrade with another codec or
`max_latency_ms`, and echoes the budget it accepted. Its self-signed certificate
travels through `--control-dir`. Turns are framed by small JSON text messages.

- **Latency budget.** TCP delivers every byte in order, so nothing can be skipped
  to meet `max_latency_ms`. Late audio plays late; both `min_latency_ms` and
  `max_latency_ms` report `null` (with `requested_max_latency_ms` preserving the
  negotiated request).
- **Uplink.** Frames leave as the microphone completes them. A call is already
  connected when speech starts, except in `cold-connect-*`, where the caller
  is already talking and frames queue until the upgrade completes.
- **Downlink.** Once the caller's turn ends, the agent's synthesizer queues 20 ms
  chunks as they are synthesized. Each is written as soon as it is
  ready and TCP accepts it. `ws-pcm16` synthesizes faster than the `tts-blackout-*`
  link carries, so its queue grows.
- **Address change.** In Epoch 3 the caller watches netlink and reconnects from
  the new address. Frames TCP accepted but never delivered are lost. Frames
  spoken while reconnecting are sent afterwards. From Epoch 4 the caller leaves
  recovery to the library. The connection stays on the old address and the
  grader records an outage.
- **Playout.** Both ends log when each frame is handed to a 48 kHz output: on arrival,
  or once everything before it has played. Nothing is buffered first and nothing speeds
  up, so a stall delays the rest of the turn. The agent's `received` keeps the arrivals. From Epoch 4 the agent logs only those, and the
  [harness](../../runner/voice/README.md#voice-timing) works out its playout. The runner adds the caller's
  [speaker delay](../../runner/voice/README.md#voice-timing). `end_receipt_lag_ms` in the agent's manifest shows how
  late the end of the turn actually arrived.

`adapter.json` reports the negotiated session, `TCP_INFO` counters, congestion
control, and the TCP, TLS and upgrade time of every connection. The first
packet of a connection also waits for ARP, which adds a round trip to `tcp_ms`.

The `aec` scenario is rejected because neither row has an echo canceller.
