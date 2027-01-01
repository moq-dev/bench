# Media Transports Benchmark (`moq-dev/bench`)

Open-source, reproducible end-to-end A/V and Voice AI media transport benchmark suite and public index ([`bench.moq.dev`](https://bench.moq.dev)), comparing Media over QUIC (JS browser and Rust native, direct and via `moq-relay`) against WebRTC (P2P and SFU) and WebSocket/TCP under controlled Linux network impairments.

## Benchmark Suites

### Video calls (A/V, epoch 1)

H.264 + Opus everywhere, built-in congestion control and adaptation only.

| Adapter | Topology | Adaptation |
| --- | --- | --- |
| `moq-native-direct` | Rust `moq` ↔ Rust `moq` (QUIC) | Single adaptive encoder (`kodecs-h264`) |
| `moq-native-relay` | Rust `moq` → `moq-relay` → Rust `moq` | Idiomatic ABR ladder (180p/360p/720p) |
| `moq-js-direct` | Chromium `@moq/publish` ↔ Rust `moq` server (asymmetric direct, zero relay hop) | Single adaptive encoder |
| `moq-js-relay` | Chromium `@moq/publish` → `moq-relay` → Chromium `@moq/watch` | Idiomatic ABR ladder (180p/360p/720p) |
| `webrtc-chrome-p2p` | Chromium ↔ Chromium (`libwebrtc`) | Built-in GCC |
| `webrtc-livekit-sfu` | Chromium ↔ LiveKit SFU ↔ Chromium | Idiomatic simulcast ladder |
| `webrtc-mediasoup-sfu` | Chromium ↔ mediasoup SFU ↔ Chromium | Idiomatic simulcast ladder |

**Scenario suites** (1:1, reported separately):

1. **Bufferbloat & dynamic rate** (`bufferbloat`): `clean`, `cellular-step`, `cellular-deep`, `av-bloat`.
2. **LiveTok parity** (`livetok-parity`): `3g` (1.5 Mbps, 75 ms, 0.5% loss), `lossy-wifi` (8 Mbps, 60 ms, 5% loss), `low-bw` (700 kbps, 40 ms), `bw-drop` (4 Mbps → 700 kbps for 20 s → 4 Mbps).

Relay and SFU rows run every impaired scenario twice (sender impaired, then receiver impaired). `moq-js-direct` runs both modes everywhere because its two ends run different stacks. Symmetric direct rows run once because the bottleneck always follows the media.

### Voice AI (`voice-epoch-4`)

Audio-only turn-taking calls (Opus 48 kHz mono at 32 kbps, plus explicit raw 24 kHz mono PCM16 for `ws-pcm16`).

| Adapter | Transport | Topology | Max-latency cap |
| --- | --- | --- | --- |
| `moq-native-direct` | QUIC | Rust `moq` ↔ Rust `moq` | Yes (100 / 1000 / 5000 ms) |
| `moq-native-relay` | QUIC | Rust `moq` → `moq-relay` → Rust `moq` | Yes (100 / 1000 / 5000 ms) |
| `moq-js-direct` | WebTransport | Chromium ↔ Bun agent | Yes (100 / 1000 / 5000 ms) |
| `moq-js-relay` | WebTransport | Chromium ↔ `moq-relay` ↔ Bun agent | Yes (100 / 1000 / 5000 ms) |
| `webrtc-chrome-default` | WebRTC UDP | Chromium ↔ Chromium (stock) | None |
| `webrtc-chrome-tuned` | WebRTC UDP | Chromium ↔ Chromium (RED + in-band FEC + audio NACK) | None |
| `webrtc-livekit-sfu` | WebRTC UDP | Chromium ↔ LiveKit SFU ↔ Chromium | None |
| `webrtc-pion-p2p` | WebRTC UDP | Go Pion ↔ Go Pion | None |
| `ws-opus` | WebSocket TCP | Go `wss://` (Opus 32 kbps) | None |
| `ws-pcm16` | WebSocket TCP | Go `wss://` (uncompressed 24 kHz PCM16) | None |

**Scenarios**: `clean`, uplink blackouts (`blackout-{500,1500}-{mid,end}`), downlink TTS blackouts (`tts-blackout-{500,1500}-{start,mid}`), mid-turn IP change (`nat-rebind`), speaking while dialing (`cold-connect-{20,80,200}`), and double-talk acoustic echo cancellation (`aec`, browser rows only). Rows that enforce a skip ceiling run every caller test (except `aec`) at 100 ms, 1000 ms, and 5000 ms.

## Measurement & Anti-Tamper Guarantees

- **Uniform black-box media boundary**: the shared harness stamps inputs (720p30 talking-head Y4M with optical frame-ID barcodes + 48 kHz pilot-stamped WAV for A/V; pinned speech corpus + room impulse responses for Voice) and grades captured outputs. Adapters never score themselves or add bespoke rate controllers.
- **Paired metrics, no subjective verdicts**: conditional scores (VMAF, ViSQOL, DNSMOS, AECMOS, WER, entity accuracy) are always published beside coverage, freeze/silence, latency, recovery, lip-sync, startup, and wire bitrate counters, with playable side-by-side MP4 or WAV evidence.
- **Kernel-enforced impairment & runtime evidence**: isolated Linux network namespaces joined by one `tc netem`-impaired `veth` (kernel >= 6.13, iproute2 >= 6.7), raw kernel counter anti-bypass checks (`impairment.report.json`), runtime-observed `adapter.json`, objective Clean integrity gates, 3 deterministic seeds per cell under an exclusive host lock, epoch-locked profiles/formulas, and all-or-nothing publication.

## Quick Start

### Check the host and run a smoke capture

On Linux, check prerequisites and run a small diagnostic capture (`webrtc-chrome-p2p` on `clean` and `low-bw` across all three seeds) inside the Nix dev shell (no `quest` installation required):

```bash
nix develop --command just doctor
nix develop --command just smoke
```

Download and verify all pinned media, Voice corpus, perceptual weights, and ASR model inputs ahead of offline media and grading work (adapter build steps may still need their normal toolchain inputs):

```bash
nix develop --command just prefetch
```

### Fast MoQ inner loop

Override the pinned `moq` flake input locally to test upstream MoQ changes:

```bash
nix develop --override-input moq path:../moq --command just quick
```

`just quick` runs seed 1 across two adapters and seven diagnostic cells: `moq-native-direct` on A/V (`clean`, `cellular-step`, `av-bloat`) and `moq-js-direct` on Voice (`clean`, `blackout-1500-mid`, `tts-blackout-1500-mid`, `nat-rebind`). It keeps all normal netem, runtime manifest, and Clean gates, never writes `index.json`, and prints paired metrics. Pass `--suite av|voice`, `--baseline`, `--adapter NAME`, `--resume`, or `--compare PATH` to narrow or diff a run. Output defaults to `.tmp/quick` (override with `BENCH_OUTPUT`).

### Full runs, site, and checks

```bash
nix develop --command just av            # Full A/V matrix (default output: runs/1/new-run)
nix develop --command just voice         # Full Voice matrix (default output: runs/voice-epoch-4/new-run)
nix develop --command just site          # Build the static site locally with synthetic data
nix develop --command just fix           # Format Nix files and .envrc
```

Install [`quest`](https://github.com/kixel-ai/quest/blob/main/SETUP.md) on the host before running the test suites (the Nix dev shell does not bundle it):

```bash
nix develop --command just check         # PR-tier checks
nix develop --command just ci            # Gate-tier checks
nix develop --command just voice-verify  # Full pinned Voice corpus verifier
```

## Published Results

After each suite's first publication, these URLs track its newest complete run:

| Suite | Summary | Tables and recordings | Example chart |
| --- | --- | --- | --- |
| Video calls | [JSON](https://bench.moq.dev/latest/summary.json) | [Markdown](https://bench.moq.dev/latest/results.md) | [Cellular step timeline](https://bench.moq.dev/latest/charts/cellular-step-sender-timeline.svg) |
| Voice AI | [JSON](https://bench.moq.dev/voice-latest/summary.json) | [Markdown](https://bench.moq.dev/voice-latest/results.md) | [Reply coverage and added delay](https://bench.moq.dev/voice-latest/charts/tts-blackout-1500-mid.svg) |

## Documentation Map

| Area | Guide |
| --- | --- |
| A/V runner, netem impairment, host monitor, calibration | [runner/README.md](runner/README.md) |
| Voice AI runner, synthesis schedule, latency sweeps, timing | [runner/voice/README.md](runner/voice/README.md) |
| Media stamper, A/V & Voice graders, perceptual meters, corpus | [grader/README.md](grader/README.md) |
| Adapter index & shared Chromium/MoQ harnesses | [adapters/README.md](adapters/README.md) |
| Verification, R2 upload, static reports, diffs, GitHub workflow | [publish/README.md](publish/README.md) |
| Astro index site & Cloudflare Worker (`bench.moq.dev`) | [site/README.md](site/README.md) |
| Project direction and non-goals | [VISION.md](VISION.md) |
