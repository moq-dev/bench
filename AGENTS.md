# moq-dev/bench

Open-source, reproducible end-to-end A/V media transport benchmark suite and public index (`bench.moq.dev`).

## Anti-Tamper & Benchmark Integrity Rules (Required)

Never game, weaken, or silently alter benchmarks to make any transport (including MoQ) look better. Fix real gaps upstream in `moq-dev/moq` or `moq-dev/kodecs` instead.

1. **No bespoke bench-only rate control or media modification**: every adapter must transport H.264 + Opus using that stack's own real built-in congestion control and adaptation (single adaptive encoder for direct/P2P, idiomatic simulcast/ABR ladder for SFUs & relays). Never add custom frame droppers, resolution downgraders, or custom pacing hacks in an adapter.
2. **Shaper enforcement & anti-bypass**: every non-clean run must route media through `moq-shaper --report`, have `moq-shaper` exit 0 (its built-in exit `verify` of forwarding and the profile's impairment phases passed), and show the impaired direction's `up.bytes`/`down.bytes` in `shaper.report.json` at `>= 50%` of measured encoded media bytes in that direction. Bind sockets on isolated loopback addresses so ICE/WebRTC or TCP/WebSocket fallbacks cannot bypass the shaper.
3. **Runtime-observed `adapter.json` only**: every adapter must populate `adapter.json` (negotiated transport, negotiated H.264/Opus codecs, encoder/decoder backend, ICE candidate pair / relay hop, pinned version/git SHA) from live runtime inspection, never hardcoded constants. Any mismatch or silent fallback voids the run.
4. **Uniform black-box media boundary & Clean sanity gate**: only the shared harness stamps input Y4M/WAV and grades captured output Y4M/WAV. Every adapter must pass Clean baseline gates (720p, ≥29 fps, VMAF/ViSQOL floors, lip sync within ±30 ms, ≥98% received frame coverage) before impaired scenarios count.
5. **Determinism, host lock, and all-or-nothing publishing**: run 3 fixed deterministic seeds per `(adapter, scenario)` cell (reporting median + IQR/range), hold an exclusive benchmark lock while sampling host CPU/RSS (voiding contended runs), and never publish partial runs or mix incompatible epochs.
6. **Epoch-locked profiles & formulas + coverage pairing**: changing any profile under `profiles/` or formula/schema under `grader/` requires bumping `epoch` / `schema_version` and never retroactively alters prior epochs. Never display conditional scores (VMAF, ViSQOL) without paired coverage and freeze/silence metrics. Publish raw `shaper.report.json`, `adapter.json`, per-frame JSONL timelines, and side-by-side MP4 evidence for every cell.

## Development

- Consume `moq`, `moq-relay`, and `moq-shaper` from the pinned `moq` Nix flake input (override locally with `--override-input moq path:../moq`).
- Use pure-Rust `kodecs-h264` via `moq` on GPU-less hosts; do not add `openh264` to the Nix `moq` binary.
- When adding Rust to `devShells.default`, keep `nixpkgs.follows = "quest/nixpkgs"` and restore `mbx`'s Cargo shim in `shellHook` per `repo-settings`.
- Run `just check` (PR tier) and `just ci` (gate tier) before pushing.

Quests: before any work, run `quest context` and follow it, unless this session already holds its rules.
Change skills upstream in kixel-ai/quest and update the host quest install.
