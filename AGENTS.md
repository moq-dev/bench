# moq-dev/bench

Open-source, reproducible end-to-end A/V and Voice AI media transport benchmark suite and public index (`bench.moq.dev`). See [VISION.md](VISION.md) and [docs/integrity.md](docs/integrity.md) (full Rules 1–8 spec).

## Benchmark Integrity (Required)

Never game, weaken, or silently alter benchmarks to make any transport (including MoQ) look better. Fix real gaps upstream in `moq-dev/moq` or `moq-dev/kodecs`.

- **Thin, honest adapters (Rules 1, 3, 8):** Transport H.264 + Opus (or raw 24 kHz mono PCM16 solely for `ws-pcm16`) using each stack's built-in congestion control and adaptation. Populate `adapter.json` strictly from runtime inspection (fail closed). No bespoke rate controllers, media pipelines, reconnect loops, log/proc/ss scrapers, `.prototype` monkey-patches, or private-symbol reach-ins.
- **Kernel-enforced black-box harness (Rules 2, 4, 5):** Run roles in separate Linux netns joined by `veth` + `tc netem` (`runner/netns.py`) with raw kernel anti-bypass counters (`impairment.report.json`). Only the shared harness stamps/grades post-warmup media. Clean gates check objective capture integrity only. Run fixed seeds (`>= 3`), exclusive host lock with contention voiding, and atomic whole-matrix publication.
- **Immutable epochs & neutral presentation (Rules 6, 7):** Published epoch profiles and grader formulas are immutable forever (changes require a new epoch; unpublished staged epochs bump `SCHEMA_VERSION`). Keep perceptual/WER scores paired with completeness/interruption context and playable receipts; restrict heat shading to objective completeness/interruption—never color-grade subjective trade-offs or invent composite winners.
- **Safe publication:** Rehearse new epochs before cutover (`publish/README.md`); never publish unverified changes into immutable R2 or waive `just ci` on host contention. Unify shared A/V and Voice primitives instead of duplicating suites.

## Development

- Consume `moq` and `moq-relay` from the pinned `moq` flake input (`--override-input moq path:../moq` locally). Use pure-Rust `kodecs-h264` on GPU-less hosts (never add `openh264`).
- Add no new Rust/Cargo crates (keep existing Rust toolchain only until `adapters/voice-moq-native/` retires onto the pinned `moq` CLI).
- Run `just check` (PR tier) and `just ci` (gate tier) before pushing.

Quests: before any work, run `quest context` and follow it, unless this session already holds its rules.
