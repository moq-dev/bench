# moq-dev/bench

Open-source, reproducible end-to-end A/V and Voice AI media transport benchmark suite and public index (`bench.moq.dev`).

## Anti-Tamper & Benchmark Integrity Rules (Required)

Never game, weaken, or silently alter benchmarks to make any transport (including MoQ) look better. Fix real gaps upstream in `moq-dev/moq` or `moq-dev/kodecs` instead.

1. **No bespoke rate control or media modification**: transport H.264 + Opus using each stack's own built-in congestion control and adaptation (single adaptive encoder for direct/P2P; idiomatic simulcast/ABR ladder for SFUs & relays). Audio-only Voice rows use Opus, or raw 24 kHz mono PCM16 solely for `ws-pcm16`. Never add custom frame droppers, resolution downgraders, or pacing hacks in an adapter.
2. **Kernel-enforced netem & anti-bypass**: every run (UDP and TCP alike) runs roles in separate unprivileged Linux netns joined by `veth` + `tc netem` (`runner/netns.py`), preventing ICE, loopback, signaling, or fallback bypass. `impairment.report.json` captures raw kernel counters proving bidirectional traffic, kernel seed readback, in-place profile steps while media flowed, and `>= 50%` of measured encoded media bytes crossing the impaired direction (media-only when cross-traffic is present). Voice NAT rebind rotates the caller netns address and records the kernel-verified transition; each epoch's policy defines whether live migration is required or non-migrating stacks are graded as outages, always preserving any genuinely observed `rebind_detected_ms`.
3. **Runtime-observed `adapter.json` only**: populate `adapter.json` (transport, codecs, software encoder/decoder backends, ICE pair / veth hop, SFU `simulcast` or relay `ladder`, pinned versions/SHAs, applied `min_latency_ms` / `max_latency_ms` with `null` for unsupported bounds) strictly from live runtime inspection—never hardcoded constants. Fail closed on any mismatch or silent fallback.
4. **Uniform black-box boundary & objective Clean gates**: only the shared harness stamps inputs and grades captured outputs. A/V runs start with an epoch-declared warmup hidden from adapters; only post-warmup media is scored, with cold start reported as `startup` metrics. Clean gates enforce objective capture integrity only (native 720p decode, coverage, silence floor, non-corrupt VMAF/ViSQOL/WER/entity sanity)—never subjective latency, cadence, or lip-sync preferences—and apply to every `kind == "clean"` cell.
5. **Determinism, uncontended measurement, atomic publication**: run fixed deterministic seeds per cell (`>= 3`, reporting median + IQR/range), measure under an exclusive host lock with verified contention monitoring (voiding contended captures), and publish whole matrices atomically—never partial runs or mixed epochs.
6. **Immutable published epochs, coverage pairing, playable receipts**: unpublished staged epochs may iterate in place with a `SCHEMA_VERSION` bump; once published, an epoch's profiles and grader formulas are immutable forever and changes require a new epoch. Never display conditional scores (VMAF, ViSQOL, DNSMOS, AECMOS, WER) without paired coverage and freeze/silence metrics. Publish raw `impairment.report.json`, `adapter.json`, timelines, `transcript.json`, and playable MP4 or WAV evidence for every cell.
7. **Neutral stats, no subjective verdicts**: keep heat shading strictly for objective delivery completeness. Report subjective trade-offs (latency, freezes/skips, lip sync, quality, bitrate, bundle size) as neutral numbers and paired trade-off frontiers without picking winners.
8. **Thin adapters & upstream-first**: adapters are paper-thin harnesses over shipped CLIs and SDKs. Do not add bespoke media pipelines, jitter buffers, reconnect loops, `RUST_LOG` regex scrapers, raw packet sniffers, `/proc/net` or `ss` scrapers, `.prototype` monkey-patches, or private-symbol reach-ins—land missing capabilities upstream in `moq-dev/moq` instead.

## Engineering & Verification Discipline

- **Prove it mechanically, don't rely on prose**: enforce integrity rules, epoch immutability (`profiles/LOCK.json`), and Rule 8 adapter bans via PR-tier tests/lints. Verify graders, alignment, and netem shapers with property-based, metamorphic, and synthetic ground-truth oracle tests—and keep all grading/verification paths strictly fail-closed with one shared `verify_seed()` across capture, `--resume`, and `publish`.
- **Keep blast radius small**: never let an automated cron publish unverified `main` straight into immutable R2. Promote a fast-forwarded release ref (`release/bench`) only after green `just ci` + rehearsal, and never waive `just ci` on host contention before merge.
- **Prune and rewrite ruthlessly**: unify shared A/V and Voice primitives (runner, registry, verifier, publisher) instead of duplicating suites. Delete dead epochs, unused speculative scorers, temporary compat branches, and bespoke crates immediately once replaced.
- **Ship fast, don't hoard pre-launch freezes**: unblock publication ASAP and iterate cleanly in new epochs rather than stalling launches or bolting on speculative shims.

## Development

- Consume `moq` and `moq-relay` from the pinned `moq` Nix flake input (override locally with `--override-input moq path:../moq`).
- Use pure-Rust `kodecs-h264` via `moq` on GPU-less hosts; do not add `openh264` to the Nix `moq` binary.
- Do not add new Rust/Cargo crates to this repo; retire `adapters/voice-moq-native/` onto the pinned `moq` CLI and drop Rust/Cargo from `flake.nix`.
- `.githooks/pre-push` enforces `just ci` (gate tier); use `just check` for fast PR-tier feedback during iteration.

Quests: before any work, run `quest context` and follow it, unless this session already holds its rules.
Change skills upstream in kixel-ai/quest and update the host quest install.
