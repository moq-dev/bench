# Adapters

Every contender row is implemented as a thin harness over its shipped CLI or SDK. Each executable lives at `adapters/<dir>/run` (with an optional `build` script beside it that the runner executes once before capture with network access).

- A/V adapters follow the [A/V adapter contract](../runner/README.md#adapter-contract).
- Voice AI adapters follow the [Voice AI adapter contract](../runner/voice/README.md#adapter-contract).

## Video calls (A/V)

| Matrix row | Adapter directory | Documentation |
| --- | --- | --- |
| `moq-native-direct` | `moq-native-direct/` → `moq-native/` | [moq-native/README.md](moq-native/README.md) |
| `moq-native-relay` | `moq-native-relay/` → `moq-native/` | [moq-native/README.md](moq-native/README.md) |
| `moq-js-direct` | `moq-js-direct/` | [moq-js-direct/README.md](moq-js-direct/README.md) |
| `moq-js-relay` | `moq-js-relay/` | [moq-js-relay/README.md](moq-js-relay/README.md) |
| `webrtc-chrome-p2p` | `webrtc-chrome-p2p/` | [webrtc-chrome-p2p/README.md](webrtc-chrome-p2p/README.md) |
| `webrtc-livekit-sfu` | `webrtc-livekit-sfu/` | [webrtc-livekit-sfu/README.md](webrtc-livekit-sfu/README.md) |
| `webrtc-mediasoup-sfu` | `webrtc-mediasoup-sfu/` | [webrtc-mediasoup-sfu/README.md](webrtc-mediasoup-sfu/README.md) |

## Voice AI

| Matrix rows | Adapter directory | Documentation |
| --- | --- | --- |
| `moq-native-direct`, `moq-native-relay` | `voice-moq-native/` | [voice-moq-native/README.md](voice-moq-native/README.md) |
| `moq-js-direct`, `moq-js-relay` | `voice-moq-js/` | [voice-moq-js/README.md](voice-moq-js/README.md) |
| `webrtc-chrome-default`, `webrtc-chrome-tuned` | `voice-webrtc-chrome/` | [voice-webrtc-chrome/README.md](voice-webrtc-chrome/README.md) |
| `webrtc-livekit-sfu` | `voice-webrtc-livekit/` | [voice-webrtc-livekit/README.md](voice-webrtc-livekit/README.md) |
| `webrtc-pion-p2p` | `voice-webrtc-pion/` | [voice-webrtc-pion/README.md](voice-webrtc-pion/README.md) |
| `ws-opus`, `ws-pcm16` | `voice-websocket-tcp/` | [voice-websocket-tcp/README.md](voice-websocket-tcp/README.md) |

## Shared modules

| Path | Purpose |
| --- | --- |
| [`chromium/`](chromium/README.md) | Shared Playwright driver, WebRTC stats, track I/O, speaker clock, LiveKit helper, and PulseAudio echo room |
| [`moq-native/`](moq-native/README.md) | Shared `moq` CLI driver used by `moq-native-direct`, `moq-native-relay`, and the server end of `moq-js-direct` |
| [`moq_relay.py`](moq_relay.py) | Pinned `moq-relay` process wrapper and live `/sessions` inspection |
| [`moq-js-build`](moq-js-build) | Offline bundler for `moq-js-relay` / `moq-js-direct` and `voice-moq-js`, skipped while its inputs hash the same |
| [`voice_session.py`](voice_session.py) | Shared Voice adapter CLI parsing and session helpers |
| [`voice_live.py`](voice_live.py), [`live_slots.py`](live_slots.py) | Shared live-netem test helpers for adapter test suites |
| [`compile.py`](compile.py) | Shared adapter build and compile helpers |
