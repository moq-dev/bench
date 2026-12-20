# [M] mediasoup SFU WebRTC adapter

## Goal

Implement the mediasoup SFU adapter (`adapters/webrtc-mediasoup-sfu/`) running
headless Chromium ↔ local mediasoup C++ SFU ↔ headless Chromium with H.264
simulcast + Opus under the runner's two-role Linux two-netns `veth` + `tc netem`
contract (`--role impaired|peer`), emitting runtime-observed `adapter.json`
including live simulcast RID evidence for `runner/simulcast.py`.

## Plan

- Pin `mediasoup` + `mediasoup-client` under `adapters/webrtc-mediasoup-sfu/` (with any required Nix build inputs in `flake.nix`) and implement the runner's two-role Linux netns contract (`--role impaired|peer`, `--local-ip`, `--peer-ip`, `--control-dir`): run the mediasoup worker (bound on `10.231.0.2`) and the unimpaired Chromium peer in `ns-peer`, and the impaired Chromium peer in `ns-impaired` (`10.231.0.1`), so stock ICE traverses the impaired `veth` without SDP host-candidate rewriting while the unimpaired leg stays on clean `ns-peer` loopback.
- Configure idiomatic 3-rung H.264 simulcast + Opus on sender Chromium and standard mediasoup consumer layer selection on receiver Chromium using `adapters/chromium/` track workers (zero bespoke bench-only rate controllers), writing per-frame native dimensions in `timestamps.json["video"]`.
- Emit `adapter.json` from Chromium `getStats()`, `RTCRtpSender.getParameters().encodings`, negotiated SDP, and mediasoup server stats/version (confirming `webrtc-udp`, H.264 + Opus, runtime `simulcast` RID observations for `runner/simulcast.py`, and selected netns `veth` ICE pair).
- Verify uniform steady-state Clean baseline gate, startup metrics, and sender/receiver impaired runs (including `cellular-deep` / `low-bw` top-down RID dormancy) pass two-netns `tc netem` anti-bypass checks (`impairment.report.json`).

## Related

- [moq-dev/bench#5](https://github.com/moq-dev/bench/issues/5) - parent WebRTC adapters issue
