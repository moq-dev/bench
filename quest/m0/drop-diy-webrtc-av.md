# [S] Drop the 4 DIY native WebRTC A/V rows (Pion and str0m)

## Goal

Remove the 4 DIY native WebRTC A/V rows (`webrtc-pion-p2p`,
`webrtc-pion-mediasdk-p2p`, `webrtc-str0m-p2p`, `webrtc-str0m-neteq-p2p`) so the
v1 A/V matrix benchmarks only real end-to-end media stacks (7 rows: 4 MoQ +
Chrome WebRTC P2P + LiveKit SFU + mediasoup SFU) before the first public epoch-1
run locks the matrix, while keeping `voice-webrtc-pion` for Voice AI.

## Plan

Decided 2026-12-24 (maintainer, `/quest-plan`):

- ✅ Drop all 4 DIY native WebRTC A/V rows before the `2027-01-05` A/V launch
  (rejected: drop only the 2 bare no-playout-buffer rows; keep all 11 A/V rows).
  Pion and `str0m` ship no video encoder, decoder, depacketizer, or A/V sync
  player, so `bench` had to maintain ~3,690 LoC of bench-only C/Go/Rust `x264` +
  `libavcodec` + playout glue and run each stack twice, causing bench-only bugs
  ([moq-dev/bench#63](https://github.com/moq-dev/bench/issues/63),
  [moq-dev/bench#105](https://github.com/moq-dev/bench/issues/105)).
- ✅ Keep `adapters/voice-webrtc-pion/` intact for Voice AI, where audio-only
  Pion is a genuine server contender.

Implementation steps:

- Delete `adapters/webrtc-pion-p2p/`, `adapters/webrtc-pion-mediasdk-p2p/`,
  `adapters/webrtc-str0m-p2p/`, and `adapters/webrtc-str0m-neteq-p2p/`.
- Remove the 4 rows from `runner/matrix.py`, `publish/catalog.json`,
  `quest.toml` (`webrtc-pion-p2p`, `str0m`), `.github/workflows/bench.yml`
  (A/V `go build` and `cargo build` steps), and `adapters/test_build.py` (update
  the expected count of A/V adapters with `build` scripts).
- Remove `x264`, `soxr`, and `ffmpeg-full.dev` from `flake.nix` if no remaining
  adapter or grader links them (keep `libopus`, `go`, `cargo`, `rustc`, and
  `rustfmt` until the remaining Go/Rust Voice adapters retire).
- Update `README.md`, `runner/README.md`, `quest/m0/README.md`,
  `quest/m1/site-and-schedule.md` (92 cells × 3 seeds = 276 captures instead of
  124 / 372), and any tests asserting the 11-row A/V matrix (`runner/test_runner.py`,
  `publish/test_publish.py`, `site/test/`).
- Run `just check` and `just ci`.

## Hosts

- linux - live netns and build tests run on Linux

## Closes

- [moq-dev/bench#63](https://github.com/moq-dev/bench/issues/63)
- [moq-dev/bench#88](https://github.com/moq-dev/bench/issues/88)
- [moq-dev/bench#105](https://github.com/moq-dev/bench/issues/105)
