# moq-dev/bench

Open-source, reproducible end-to-end A/V media transport benchmark suite and public index (`bench.moq.dev`).

## Anti-Tamper & Benchmark Integrity Rules (Required)

Never game, weaken, or silently alter benchmarks to make any transport (including MoQ) look better. Fix real gaps upstream in `moq-dev/moq` or `moq-dev/kodecs` instead.

1. **No bespoke bench-only rate control or media modification**: every adapter must transport H.264 + Opus using that stack's own real built-in congestion control and adaptation (single adaptive encoder for direct/P2P, idiomatic simulcast/ABR ladder for SFUs & relays). Audio-only Voice AI adapters may transport Opus, or raw 24 kHz mono PCM16 binary frames solely for the explicit `ws-pcm16` row. Never add custom sender-side frame droppers, resolution downgraders, or pacing hacks in an adapter, and never replace the playout of a stack that ships its own player. A library that ships none (Pion, str0m) may use one shared, fixed receiver buffer, with a production application's published constants unchanged, never tuned to our profiles, and labeled on its published rows.
2. **Netem enforcement & anti-bypass**: every run uses the unprivileged Linux two-netns `veth` + `tc netem` backend, for UDP and TCP alike (shared core: `runner/netns.py`). The runner itself launches each role in its own namespace (`10.231.0.1` impaired, `10.231.0.2` peer), so ICE, loopback, signaling, or TCP/WebSocket fallbacks cannot bypass the impairment. `impairment.report.json` includes raw kernel counters and proves `>= 50%` of measured encoded media bytes crossed the impaired direction. Every m0 run, Clean included, must show traffic both ways, the cell's seed read back from the kernel, and every profile step applied in place while media flowed. Voice NAT rebind rotates the caller netns address and requires a positive live-flow transition count.
3. **Runtime-observed `adapter.json` only**: every adapter must populate `adapter.json` (negotiated transport, negotiated codecs, encoder/decoder backend, ICE candidate pair / relay hop or veth binding, SFU `simulcast` or relay `ladder` observations, pinned version/git SHA, and Voice `max_latency`) from live runtime inspection, never hardcoded constants. Any mismatch or silent fallback voids the run.
4. **Uniform black-box media boundary & Clean sanity gate**: only the shared harness stamps input Y4M/WAV and grades captured output Y4M/WAV. Every A/V run starts with the same declared warmup (`warmup_s` in `profiles/epoch-1/policy.toml`), which adapters never learn. Only later media is scored. Report cold start as `startup` metrics (first frame, first 720p frame, first audio) beside the scores. Every A/V adapter must pass Clean baseline gates over the scored window (every frame decoded at native 1280x720, ≥29 fps, VMAF/ViSQOL floors, lip sync within ±30 ms, ≥98% received frame coverage) and reach 720p within the warmup. Voice AI adapters must pass 48 kHz mono PCM16 capture, ≥98% speech-frame coverage, ViSQOL v3, WER, and high-stakes entity-accuracy floors before impaired scenarios count.
5. **Determinism, host lock, and all-or-nothing publishing**: run 3 fixed deterministic seeds per `(adapter, scenario)` cell (reporting median + IQR/range), hold an exclusive benchmark lock while sampling host CPU/RSS (voiding contended runs), and never publish partial runs or mix incompatible epochs.
6. **Epoch-locked profiles & formulas + coverage pairing**: changing any profile under `profiles/` or formula/schema under `grader/` requires bumping `epoch` / `schema_version` and never retroactively alters prior epochs. Until the first public publication, m0 profiles and formulas may change in place at `epoch = 1` with a `SCHEMA_VERSION` bump (now 5). After it, every such change needs a new epoch. Never display conditional scores (VMAF, ViSQOL) without paired coverage and freeze/silence metrics. Publish raw `impairment.report.json`, `adapter.json`, per-frame or `voice-timeline.jsonl` timelines, `transcript.json`, and playable side-by-side MP4 or `conversation.wav` evidence for every cell.

## Development

- Consume `moq` and `moq-relay` from the pinned `moq` Nix flake input (override locally with `--override-input moq path:../moq`).
- Use pure-Rust `kodecs-h264` via `moq` on GPU-less hosts; do not add `openh264` to the Nix `moq` binary.
- When adding Rust to `devShells.default`, keep `nixpkgs.follows = "quest/nixpkgs"` and restore `mbx`'s Cargo shim in `shellHook` per `repo-settings`.
- Run `just check` (PR tier) and `just ci` (gate tier) before pushing.

Quests: before any work, run `quest context` and follow it, unless this session already holds its rules.
Change skills upstream in kixel-ai/quest and update the host quest install.
