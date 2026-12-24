# [M] LiveKit SFU WebRTC adapter

## Goal

Implement the LiveKit SFU adapter (`adapters/webrtc-livekit-sfu/`) running
headless Chromium ↔ local LiveKit Go SFU ↔ headless Chromium with H.264
simulcast + Opus under the runner's two-role Linux two-netns `veth` + `tc netem`
contract (`--role impaired|peer`), emitting runtime-observed `adapter.json`
including live simulcast RID evidence for `runner/simulcast.py`.

## Plan

- Package/pin `livekit-server` in `flake.nix` and implement the runner's two-role Linux netns contract (`--role impaired|peer`, `--local-ip`, `--peer-ip`, `--control-dir`): run `livekit-server` (bound on `10.231.0.2`) and the unimpaired Chromium peer in `ns-peer`, and the impaired Chromium peer in `ns-impaired` (`10.231.0.1`), so stock ICE traverses the impaired `veth` without SDP host-candidate rewriting while the unimpaired leg stays on clean `ns-peer` loopback.
- Drive sender and receiver Chromium using `adapters/chromium/` track workers and `livekit-client` with idiomatic 3-rung H.264 simulcast + Opus (no bespoke external rate controller), writing per-frame native dimensions in `timestamps.json["video"]`.
- Emit `adapter.json` from Chromium `getStats()`, `RTCRtpSender.getParameters().encodings`, negotiated SDP, and LiveKit server stats/version (confirming `webrtc-udp`, H.264 + Opus, runtime `simulcast` RID observations for `runner/simulcast.py`, and selected netns `veth` ICE pair).
- Verify uniform steady-state Clean baseline gate, startup metrics, and sender/receiver impaired runs (including `low-bw` top-down RID dormancy) pass two-netns `tc netem` anti-bypass checks (`impairment.report.json`).

## Waiting

- moq-dev/bench: [#77](https://github.com/moq-dev/bench/issues/77) fixes shared capture attached to a track that is already playing. The adapter is complete, but LiveKit announces tracks only after media flows, so its audio is stamped 14 to 17 ms late and Clean fails the ±30 ms lip-sync gate on some seeds. Once #77 is fixed on `main`, merge it, attach capture the new way, run Clean and `low-bw` through `python3 -m runner`, then delete this quest

## Related

- [moq-dev/bench#5](https://github.com/moq-dev/bench/issues/5) - parent WebRTC adapters issue
