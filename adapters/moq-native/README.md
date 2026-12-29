# MoQ Native

`moq-native-direct` and `moq-native-relay` run the `moq` and `moq-relay` that
the flake pins. This directory only starts them, reads what they report, and
converts it to the runner's capture contract. [MoQ JS Direct](../moq-js-direct/)
reuses `adapter.py` for its server end.

```sh
quest gate nix develop --command python3 -m unittest discover -v -s adapters/moq-native
quest gate nix develop --command python3 -m runner .tmp/smoke --adapter moq-native-direct --scenario low-bw
```

| Row | Path | Video |
| --- | --- | --- |
| `moq-native-direct` | `moq --connect` ↔ `moq --listen` | One adaptive 720p encoder |
| `moq-native-relay` | `moq` → `moq-relay` → `moq` | 720p, 360p and 180p renditions; the player's ABR picks |

The impaired role always dials `10.231.0.2`. The direct peer listens on that
address. The relay listens on all addresses in the peer namespace so the
unimpaired player or publisher and the exporters can dial `127.0.0.1`.

## Settings

Bitrate, congestion control, playback delay and audio stretch are the stack's
defaults. The rest:

- `--software` keeps the encoder at `kodecs-h264` on hosts with a GPU too. The
  flake builds `moq` with upstream's `kodecs-h264-encode` feature, which the
  default package leaves out.
- `--demand` holds frame 0 until the player subscribes. When playback starts,
  `import raw --metrics` flushes the first picture and sample's timestamp.
  The adapter converts `clock + pts` from Unix to monotonic milliseconds and
  publishes `origin.json` for the runner's live profile steps. It reads both the
  pinned CLI's microsecond records and the versioned millisecond envelope of
  newer ones, and records the same `player` manifest for either.
- `--linger 15s` keeps the finished broadcast up while a slow link drains. The
  player leaving ends it.
- The relay row's `--rendition` flags follow the SFU rows' halving ladder.
  In sender mode, after the player starts the clip, two peer-side
  `moq export` processes also request low and mid on loopback. They discard
  the compressed H.264 stream without decoding or subscribing to audio.
- TLS verification is off, since the namespaces hold no other host, and the
  WebSocket fallback is disabled.

The publisher's media report is read by a second local `moq`. `moq` exits when
any of its stages ends, so reading it in the same process would cut the linger
short. The publisher's one-second clock starts before frame 0. In relay
sender mode the peer signals the reader once both exporters produce H.264,
so a tick during subscription setup cannot become the first sample. The
first media second also releases the reader if congestion suppresses a
rung. The publisher sends final counters at EOF. The runner still requires
a full clip's worth of advancing reports on Clean, including warmup.

Timestamps are `moq play`'s own hand-off times. The runner adds the
[display and speaker delay](../../runner/README.md#presentation).

`moq play` writes one file size, the ladder's 1280x720, and scales smaller
renditions up to it, [bilinear](../../grader/README.md#picture-size) as in its window. Its metrics log the size each picture was decoded at, which
is what the row reports, so a scaled picture never counts as native 720p.
