# [M] Chrome WebRTC P2P adapter

## Goal

Implement the Chrome WebRTC P2P adapter (`adapters/webrtc-chrome-p2p/`) driving
two headless Chromium peers (`libwebrtc`, H.264 + Opus, single adaptive
encoder) across the runner's two-role Linux two-netns `veth` + `tc netem`
boundary (`--role impaired|peer`), capturing black-box decoded video/audio with
per-frame native dimensions and emitting a runtime `adapter.json` populated
from WebRTC `getStats()`.

## Plan

- Use the shared `adapters/chromium/` track-level workers to inject the harness-stamped Y4M + WAV into sender Chromium and capture decoded video frames (with per-frame native `width`/`height` in `timestamps.json["video"]`) + PCM audio on receiver Chromium with wall-clock presentation timestamps.
- Negotiate H.264 (`setCodecPreferences`) + Opus only; fail loud if `getStats()` reports any other codec. Keep stock libwebrtc GCC and SDP untouched (no start-bitrate or degradationPreference hacks).
- Implement the runner's two-role Linux netns contract (`--role impaired|peer`, `--local-ip`, `--peer-ip`, `--control-dir`): exchange SDP out-of-band via `--control-dir` and let stock ICE negotiate directly over the isolated `veth` endpoints (`10.231.0.1` <-> `10.231.0.2`) without SDP candidate rewriting.
- Populate `adapter.json` directly from `RTCPeerConnection.getStats()` (selected candidate pair matching the netns `veth` endpoints, negotiated codecs, encoder/decoder implementations, Chromium version, bytes sent/received, native `decoded_sizes`).
- Verify uniform steady-state Clean baseline gate, startup metrics, and impaired runs (both sender and receiver impaired) pass two-netns `tc netem` anti-bypass checks (`impairment.report.json`).

## Related

- [moq-dev/bench#5](https://github.com/moq-dev/bench/issues/5) - parent WebRTC adapters issue
