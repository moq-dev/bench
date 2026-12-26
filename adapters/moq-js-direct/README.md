# MoQ JS Direct

A call between **one browser and one server**, over WebTransport with no relay.
Chromium runs `@moq/publish` or `@moq/watch`. The other end is a Rust `moq`
process. **This row is not browser to browser**, because a browser cannot accept
a WebTransport session. For two browsers, see [MoQ JS Relay](../moq-js-relay/).

```sh
quest gate nix develop --command python3 -m runner .tmp/js-direct --adapter moq-js-direct --scenario low-bw
```

The impaired role is always Chromium, which dials. The peer role is always
`moq --listen` on `10.231.0.2`.

| Mode | Impaired (Chromium) | Peer (`moq --listen`) |
| --- | --- | --- |
| `sender` | `@moq/publish` | `play` |
| `receiver` | `@moq/watch` | `import raw` |

The two modes therefore measure different encoders and players, so do not read
one as the mirror of the other. Clean runs in both modes for the same reason.

`run` adds only the wiring. The page, driver and browser evidence come from
[`moq-js-relay`](../moq-js-relay/), and the server's commands and evidence from
[`moq-native`](../moq-native/), at the same `moq` pin.

## Compared with the relay row

The capture, 720p output file, on-demand encoding, automatic playback delay and
10 s playout tail are the same. These differ:

| Difference | Why |
| --- | --- |
| One adaptive 720p encoder instead of three renditions | A ladder lets a relay choose per viewer. Here the encoder follows the only viewer's link |
| `kodecs-h264` encodes and decodes at the peer | It is what the flake's `moq` runs without a GPU. `--software` keeps hosts with one the same |
| `moq` encodes Constrained Baseline, the page Main | Each stack's own setting. Both pick about 4 Mbps on Clean by themselves |
| Opus runs at 32 kbps mono from the page and 99 kbps stereo from `moq` | Each ships its own [bitrates](../../runner/README.md#bitrate-demand), and `moq` codes the mono clip as stereo |
| The peer's timestamps are `moq play`'s hand-off times | It has no page. The runner adds the same display and speaker delay to every native player |
| The certificate port is fixed at 4443 | `moq` serves its certificate hash on the TCP port it was given, and logs only the QUIC one |

## Known gap

Clean `receiver` can fail the ±30 ms lip-sync gate. `@moq/watch` allows for the
speaker's delay but not the screen's, so the sound leads the picture by about
30 ms: https://github.com/moq-dev/moq/issues/13684. Fix it there, never here.

## Evidence

Fields match the relay and native rows where they report the same thing.

- `ends` names what ran in each role: the version Chromium reported, and the
  server binary's own `--version`.
- `topology` is `direct-browser-server`.
- `hop` is Chromium's socket. The run fails unless the server accepted that same
  address over HTTP/3, so no relay or raw QUIC client can sit in between.
- `estimates` are Chromium's `WebTransport.getStats()` rates when it sends. When
  the server sends, they are the rates its encoders follow, from its trace log,
  because its media report omits them. The run fails without any.
- `encoded_bytes` sums the publisher's encoder counters.
- `player` holds the counters of whichever player ran.

The control directory carries `server.json` (port and certificate hash),
`accepted.json` (the address the server saw) and `left` (Chromium has exited),
besides the [relay row's files](../moq-js-relay/README.md).
