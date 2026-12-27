# Media Transports Benchmark (`moq-dev/bench`)

Open-source, reproducible end-to-end A/V media transport benchmark suite and public interactive index (`bench.moq.dev`) comparing Media over QUIC (JS browser and Rust native, direct and via `moq-relay`) against multiple WebRTC stacks (P2P and SFU) under controlled network impairments.

## v1 Matrix (H.264 + Opus everywhere, built-in adaptation only)

| Transport | Topology | Adaptation |
| --- | --- | --- |
| MoQ Native Direct | Rust `moq` ↔ Rust `moq` (QUIC) | Single adaptive encoder (`kodecs-h264`) |
| MoQ Native Relay | Rust `moq` → `moq-relay` → Rust `moq` | Idiomatic ABR ladder |
| MoQ JS Direct | Chromium `@moq/publish` ↔ Rust `moq` server (asymmetric direct, zero relay hop) | Single adaptive encoder (outbound + inbound `--listen` allocator) |
| MoQ JS Relay | Chromium `@moq/publish` → `moq-relay` → Chromium `@moq/watch` | Idiomatic ABR ladder |
| Chrome WebRTC P2P | Chromium ↔ Chromium (`libwebrtc`) | Built-in GCC |
| LiveKit SFU | Chromium ↔ LiveKit SFU ↔ Chromium | Idiomatic simulcast ladder |
| mediasoup SFU | Chromium ↔ mediasoup SFU ↔ Chromium | Idiomatic simulcast ladder |

## Scenario Suites (1:1, reported separately)

1. **Bufferbloat & dynamic-rate** (queuing until tail-drop via Linux `tc netem`): `clean`, `cellular-step`, `cellular-deep`, `av-bloat`.
2. **LiveTok-parity lossy & capped** (apples-to-apples comparison): `3g` (1.5 Mbps, 75 ms, 0.5% loss), `lossy-wifi` (8 Mbps, 60 ms, 5% loss), `low-bw` (700 kbps, 40 ms), `bw-drop` (4 Mbps → 700 kbps for 20 s → 4 Mbps).

Relay and SFU rows run every limited scenario twice, with the sender and then the receiver behind the limited link. So does MoQ JS Direct, whose two ends differ. The other direct rows run the same program at both ends, and the limited direction always carries the media, so they run once.

## Black-Box Measurement & Anti-Tamper Guarantees

- **Uniform black-box media boundary**: the harness stamps a 720p30 talking-head clip (`corpus.moq.dev`) with optical frame-ID barcodes and 48 kHz speech audio with sync markers, and grades captured output Y4M + WAV. Adapters never score themselves or inject custom rate controllers.
- **Perceptual & raw metrics (paired with coverage)**: frame-matched VMAF + `frames_received_pct`, freeze % / max freeze, effective FPS, ViSQOL v3 full-band audio MOS + `audio_coverage_pct` + `silence_pct`, glass-to-glass audio/video latency (p50/p95/p99), sustained recovery after capacity returns, lip-sync offset (ms + ITU-R BT.1359 pass %), TTFF, and playable side-by-side MP4s.
- **Anti-tamper verification**: isolated network namespaces joined by one `tc netem`-impaired `veth`, raw kernel counters + media byte-floor anti-bypass check (`impairment.report.json`), runtime-observed `adapter.json` (actual transport/codecs/versions), Clean baseline sanity gate, 3 deterministic seeds per cell with exclusive host lock, epoch-locked profiles/formulas, and all-or-nothing publication.

## Development

[Stamp inputs and grade a capture](grader/README.md) with the shared timestamp contract and formulas.

[Run the A/V matrix](runner/README.md) or check a single adapter against the epoch-1 profiles.

## Reproduce in one command

Inside the Nix development shell, check the host and run a small diagnostic capture
without installing `quest`.

```bash
nix develop --command just doctor
nix develop --command just smoke
```

Use `nix develop --command just prefetch` to download and verify all pinned media,
Voice assets, perceptual weights, and the Parakeet model before offline media and
grading work. Adapter build steps may still need their normal toolchain inputs.

After each suite’s first publication, these links follow its newest complete run.
The JSON includes component versions, Clean measurements and immutable chart URLs.

| Suite | Summary | Tables and recordings | Example chart |
| --- | --- | --- | --- |
| Video calls | [JSON](https://bench.moq.dev/latest/summary.json) | [Markdown](https://bench.moq.dev/latest/results.md) | [Cellular step timeline](https://bench.moq.dev/latest/charts/cellular-step-sender-timeline.svg) |
| Voice AI | [JSON](https://bench.moq.dev/voice-latest/summary.json) | [Markdown](https://bench.moq.dev/voice-latest/results.md) | [Reply coverage and TTFA](https://bench.moq.dev/voice-latest/charts/tts-blackout-2000.svg) |

[Publish a run](publish/README.md) to `bench.moq.dev`, or [work on the site](site/README.md) with synthetic data.

Install [`quest`](https://github.com/kixel-ai/quest/blob/main/SETUP.md) on the host before running checks (the Nix dev shell does not bundle it):

```bash
nix develop --command just check   # PR checks
nix develop --command just ci      # Full gate checks
```

Override the pinned `moq` checkout locally while testing MoQ fixes:

```bash
nix develop --override-input moq path:../moq
nix develop --override-input moq path:../moq --command just quick
```

`just quick` runs one deterministic seed through the five-scenario diagnostic
inner loop (`clean`, `cellular-step`, `av-bloat`, `blackout-1500-mid`,
`tts-blackout-2000`, and `nat-rebind`). It keeps the normal netem, runtime
manifest, and Clean gates, never writes `index.json`, and prints paired
quality, coverage, interruption, and recovery metrics. Use `--suite av|voice`,
`--baseline`, `--adapter`, `--resume`, or `--compare PATH` to narrow or compare
the run. The output defaults to `.tmp/quick`.
