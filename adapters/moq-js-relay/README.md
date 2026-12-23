# MoQ JS Relay

Chromium with `@moq/publish` → `moq-relay` → Chromium with `@moq/watch`, over
WebTransport. Run from the repository root on an idle benchmark host.

```sh
quest gate nix develop --command python3 -m runner .tmp/js-relay --adapter moq-js-relay --scenario low-bw
```

The dev shell builds the page, driver and relay from the pinned `moq` input
into `$BENCH_MOQ_JS_RELAY`, because the capture namespaces have no network.

One process and one browser run per [role](../../runner/README.md#adapter-contract).

| Role | Processes |
| --- | --- |
| `impaired` | Chromium, dialing the relay at `10.231.0.2` across the `veth` |
| `peer` | `moq-relay`, and Chromium dialing it at `127.0.0.1` |

The roles hand over through the control directory.

| File | Meaning |
| --- | --- |
| `relay.json` | The relay's port and certificate hash, which both browsers pin |
| `recording` | The receiver's audio graph runs, so the source clock can start |
| `origin.json` | Frame 0 started playing |
| `sent` | The source clip ended. Queued media still drains |
| `received` | The receiver finished its playout tail, so both roles can stop |

## Media

- **Publish.** Three on-demand H.264 renditions cap the pixel count at full, a
  quarter and a sixteenth. MoQ chooses each bitrate and what to send. Opus
  targets 64 kbps. Chromium's `WebTransportStats` feature, which MoQ's own
  browser benchmark also enables, gives the allocator its QUIC send estimate. A
  session without estimates fails.
- **Watch.** The player keeps its automatic delay and rendition choice. Every
  paint is copied from its canvas onto a 720p surface and logged with the size
  the decoder produced.
- **Speaker.** A WebAudio tap records what the player renders, silence included.
  A new timestamp starts only when the audio context's clock really moved.

## Evidence

- `hop` pairs the URL Chromium dialed with its socket in `/proc/net/udp`. A
  WebSocket or a dial to any other host voids the run. `connection` counts dials
  and sessions per role.
- `ladder.catalog_renditions` is the catalog the subscriber received.
  `ladder.active_renditions` is what the publisher's encoders produced.
- `encoded_bytes.up` sums the encoder counters. `encoded_bytes.down` is the
  relay's subscriber payload counter, which includes the catalog and media
  framing. That only raises the anti-bypass floor.
- `encoder` and `decoder` name the WebCodecs classes that ran. Chromium does not
  expose the codec library behind them.
- `playout.gaps` lists runs of samples the player's render worklet owed and did
  not supply while the clip played, in milliseconds after the origin. No gate
  reads it.
