# Voice AI over MoQ JS

One pair of endpoints serves both rows of the [Voice runner](../../runner/voice/README.md).

| Row | Path |
| --- | --- |
| `moq-js-direct` | Chromium ↔ the agent's own WebTransport server |
| `moq-js-relay` | Chromium ↔ `moq-relay` ↔ the agent, with the relay beside the agent |

The caller is Chromium with `@moq/publish` as the microphone and `@moq/watch` as
the speaker. The agent is a Bun process with `@moq/net`, `@moq/hang` and libopus
(libav.js). The relay hop is the only difference between the rows. Before capture the runner
builds the page, agent and worker offline in `.tmp/voice-moq-js/` using the
pinned MoQ sources, packages and libav from the dev shell.

Run from the repository root.

```sh
quest gate nix develop --command python3 -m unittest discover -v -s adapters/voice-moq-js
quest gate nix develop --command python3 -m runner.voice .tmp/smoke --adapter moq-js-direct --profile nat-rebind
```

## Session

Media uses WebTransport only. The client disables the WebSocket fallback, and the
driver voids the capture if Chromium opens a WebSocket or dials another host.

- **Uplink.** Opus at 32 kbps leaves as the microphone hears it. The source declares
  `kind: "voice"`, as `Publish.Source.Microphone` does, so silence is not sent. The agent
  subscribes with `max_latency_ms` as its maximum delay, so it
  waits that long for a missing group and then skips it. Every skip is in `agent.gaps`.
- **Downlink.** The agent encodes each chunk as it is synthesized, and dates it in the future. `synthesizer.ts` keeps that schedule in its
  own worker, as a TTS service would, so a busy agent can't slow synthesis down. The player's 10 s `lookahead` holds
  whatever has arrived. The caller's `first_playout` event dates when the reply became audible.
- **Speaker clock.** The [shared clock](../chromium/speaker.mjs) dates the recording from
  `getOutputTimestamp()` and tracks confirmed jumps over one 20 ms Opus frame. If Chromium's
  audio thread stalls, the clock reads late until it catches up. Those jumps are withdrawn, and
  `playout.speaker_withdrawn_ms` adds them up. The speaker was silent for that long, but the recording
  isn't, so the runner voids the capture if it is above zero.
- **Turns.** The agent replies when the caller's track finishes. While a call is
  down the microphone stays open, so the end of the turn waits for the reconnect.
- **Cold connect.** The caller speaks as it dials. `@moq/publish` keeps
  `max_latency_ms` of speech for its first subscriber and drops what is older.
- **Address change.** The client redials with its stock backoff. A dial that takes over
  500 ms is hedged with a second one, so `dials` may list a loser.
- **Caller playout.** The reply is dated by `getOutputTimestamp()`, when the speaker plays it.
  `presentation.audio_output_ms` is the delay that includes, from the player's own context.
- **Agent hand-off.** Uplink audio is dated when the agent can hand it to its recognizer: on
  arrival, or once everything before it has played at 48 kHz. `received` keeps the arrivals. From Epoch 4 the agent logs only those, and the
  [harness](../../runner/voice/README.md#voice-timing) works out its playout. `agent.end_receipt_lag_ms`
  shows how much longer the last packet took than the promptest one.
- **Echo.** Voice Epoch 3 keeps the synthetic Web Audio room for its Epoch 3 compatibility rows. Epoch 4
  uses the shared PulseAudio room from `adapters/chromium/room.py`, with the browser track requesting
  `echoCancellation: false`, `noiseSuppression: false`, and `autoGainControl: false`. The complete
  `getSettings()` object is carried in `adapter.json`, and `aec_mode: "off"` records the live
  uncancelled baseline. The room echoes the reply throughout the call with the pinned response
  and 80 ms acoustic delay. The caller's clip starts `far_lead_ms` after the reply becomes audible.

## Known limits

- Chromium 161's network service still crashes when an address goes away while a page opens
  WebTransport streams. It also happens without MoQ. The redial after the crash is
  part of the `nat-rebind` score.
- After an address change, the relay passes the last words on at once but holds the
  [end of the track](https://github.com/moq-dev/moq/issues/13385) until the old connection
  idles out. In Epoch 3 the Relay agent answers about 9 s late. In the Epoch 4
  live tests, both Direct and Relay reconnect and answer within the 8 s recovery
  window. If the new path stays offline, the caller retains the codec announced
  before the address change and the missing reply scores as silence.
- Direct connects about two round trips later than Relay. At least part of that is
  [`@moq/web-transport`](https://github.com/moq-dev/web-transport/issues/706), whose
  server cannot select a subprotocol, so MoQ negotiates in SETUP.
