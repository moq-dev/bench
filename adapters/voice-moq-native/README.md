# Voice AI over native MoQ

One Rust executable serves both rows of the [Voice runner](../../runner/voice/README.md).

| Row | Path |
| --- | --- |
| `moq-native-direct` | The caller dials the agent's own QUIC listener |
| `moq-native-relay` | The caller dials the flake's `moq-relay`, spawned beside the agent |

Run from the repository root. The namespaces have no network, so the first
command also fetches crates. The runner builds the adapter before its first call.

```sh
quest gate nix develop --command cargo test --locked --release --manifest-path adapters/voice-moq-native/Cargo.toml
quest gate nix develop --command python3 -m unittest discover -v -s adapters/voice-moq-native
quest gate nix develop --command python3 -m runner.voice .tmp/smoke --adapter moq-native-direct --profile nat-rebind
```

## Session

This is a thin WAV driver around moq's shipped crates, because `moq play` has no
`--lookahead`. It adds no pacing, rate control or frame dropping. `Cargo.toml`
and the flake pin the same moq commit, and a test holds them together.

- **Codec.** Both ways send moq's `Kind::Voice` Opus at 48 kHz mono and 32 kbps.
- **Latency budget.** The agent hears the uplink through
  `moq_audio::decode::Consumer` with `delay.max` set to `max_latency_ms`. Speech
  later than that is skipped. The caller's manifest reports the budget the agent
  resolved, sent back on a `session.json` track.
- **Uplink.** Frames leave as the microphone completes them. A call is already
  connected when speech starts, except in `cold-connect-*`, where the caller
  is already talking.
- **Downlink.** Once the caller's turn ends, the agent publishes each 20 ms chunk of
  the reply as it is synthesized. The caller plays it through
  `moq_watch::Player` with 30 s of `lookahead`.
- **Playout.** Both ends log hand-off times: the player's own schedule at the caller, and
  arrival at the agent, or once everything before it has played. The agent's `received`
  keeps the arrivals. From Epoch 4 the agent logs only those, and the
  [harness](../../runner/voice/README.md#voice-timing) works out its playout. The runner adds the caller's
  [speaker delay](../../runner/voice/README.md#voice-timing).
- **Address change.** In Epoch 3 the caller moves its live QUIC session to a new
  socket and keeps the same broadcasts. From Epoch 4 the adapter leaves migration
  to the stack. The pinned client stays on its old address, so the call times out
  and the grader records an outage.
- **Relay.** The last hop to the agent stays on the agent's veth address and
  never crosses netem. `peer_history` comes from the relay's session list.

The player can miss the opening of a reply that arrives within a round trip of
its first packet, as [moq-dev/moq#13367](https://github.com/moq-dev/moq/issues/13367) tracks.

The `aec` scenario is rejected because the driver simulates no room, so there is no
echo for moq's canceller to remove.
