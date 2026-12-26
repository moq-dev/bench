# MoQ JS Relay

Chromium with `@moq/publish` → `moq-relay` → Chromium with `@moq/watch`, over
WebTransport. Run from the repository root on an idle benchmark host.

```sh
quest gate nix develop --command python3 -m runner .tmp/js-relay --adapter moq-js-relay --scenario low-bw
```

Before capture the runner builds the shared page offline in `.tmp/moq-js-relay/`
using the pinned MoQ sources, packages and libav from the dev shell. The relay
is the native rows' `moq-relay`, from the same pin.

[MoQ JS Direct](../moq-js-direct/) shares `browser.py`, `driver.mjs` and the page, all on the [shared driver](../chromium/).

Each [role](../../runner/README.md#adapter-contract) runs one browser.

| Role | Processes |
| --- | --- |
| `impaired` | Chromium, dialing the relay at `10.231.0.2` across the `veth` |
| `peer` | `moq-relay`, and Chromium dialing it at `127.0.0.1` |

In sender mode two peer-side `moq export` processes request `video/low` and
`video/mid` over loopback. They discard H.264 without decoding or requesting
audio. In receiver mode only the player requests renditions.

The roles hand over through the control directory.

| File | Meaning |
| --- | --- |
| `relay.json` | The relay's port and certificate hash, which both browsers pin |
| `sessions.json` | Source sockets the relay reports as connected at the end of the clip |
| `recording` | The receiver's audio graph runs, so the source clock can start |
| `origin.json` | Frame 0 started playing |
| `sent` | The source clip ended. Queued media still drains |
| `received` | The receiver finished its playout tail, so both browsers can stop |
| `left` | In sender mode the publisher collected its final report and closed its browser, so the relay can stop |
| `written` | The receiver wrote its media, so both roles can exit together |

## Media

Both ends use the shared [track source and capture](../chromium/).

- **Publish.** `@moq/publish` captures the source's two tracks as it would a camera
  and microphone. Three on-demand H.264 renditions follow the SFU rows' halving
  ladder. MoQ chooses every bitrate, Opus's included, and what to send, from
  Chromium's own `WebTransport.getStats()` estimate.
- **Watch.** The player keeps its automatic delay and rendition choice. Each
  picture goes to the capture the moment the player paints it, at the size the
  decoder produced. The next animation callback and one measured scanout
  date the frame. An AudioWorklet records the player's speaker samples,
  silence included, at the device rate. `getOutputTimestamp()` dates the
  samples and `run` resamples them to 48 kHz.

## Evidence

Fields match [the native rows](../moq-native/) where both report the same thing.

- `hop` pairs the URL Chromium dialed with the one socket in `/proc/net/udp`
  also present in the relay's live `/sessions` table. A
  WebSocket or a dial to any other host voids the run. `connection` counts dials
  and sessions per role.
- `ladder.catalog_renditions` is the catalog the subscriber received.
  `ladder.active_renditions` is what the publisher's encoders produced.
- `publisher_reports` samples the send estimate, and each encoder's target and
  output, once a second on the capture's clock. `estimates` lists its send rates.
  The run fails without any.
- `encoded_bytes.up` sums the encoder counters. `encoded_bytes.down` is the
  relay's egress payload counter, which includes the catalog and media framing.
  That only raises the anti-bypass floor.
- `encoder` and `decoder` name the WebCodecs classes that ran. Chromium does not
  expose the codec library behind them.
- `player` holds the player's own counters, such as audio underruns and stalls.
