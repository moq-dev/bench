# [M] Add interactive side-by-side comparator, Methodology Cards, and cell repro receipts

## Goal

Upgrade `bench.moq.dev` with a synchronized side-by-side two-stack video and
timeline comparator (`/[suite]/[scenario]/compare/`), auto-generated
Methodology Cards derived directly from live `run.json` / `adapter.json`
observations, and copyable "Reproduce this exact cell" CLI receipts on every
cell page.

## Plan

Decided 2026-12-25 (maintainer, `/quest-plan`):

- ✅ Populate Methodology Cards strictly from runtime-observed `run.json` /
  `adapter.json` fields so disclosures never drift stale across `flake.lock`
  bumps (rejected: rely solely on hand-edited prose bullets).
- ✅ Keep comparisons neutral (`AGENTS.md` Rule 7): stacks remain listed
  alphabetically without subjective winner badges or color-ranked trade-offs.
- ✅ Require `/quest/m0/harness-diagnostics-and-voice-blindness.md` under
  `## Required` so Step 3's copyable `--mode`/`--seed` cell repro receipts
  cannot be published before `runner` implements those flags (rejected: leave
  under `## Related` and risk publishing broken CLI recipes).

Implementation steps:

1. **Add synchronized two-stack comparator (`site/src/pages/[suite]/[scenario]/compare.astro`)**:
   - Generate one static compare page per A/V `(suite, scenario)` that accepts
     query parameters `?a=<adapter>&b=<adapter>&mode=<sender|receiver>&seed=<1|2|3>`
     (defaulting to the first two alphabetically listed stacks available for
     that scenario and mode) with stack/mode/seed pickers.
   - Play both stacks' `comparison.mp4` videos in lockstep (shared play/pause,
     seek, playback rate, and drift resync) and render an overlaid dual-stack
     SVG timeline from both `timeline.jsonl` files (video delay, lip sync,
     freeze lanes, resolution bands, and `wire_series.jsonl` link throughput /
     drops when available) wired through `site/src/scripts/scrubber.ts`.
   - Link to the comparator from each scenario page
     (`site/src/pages/[suite]/[scenario]/index.astro`) and cell page
     (`site/src/pages/[suite]/[scenario]/[mode]/[adapter].astro`).

2. **Add auto-generated Methodology Cards (`site/src/components/MethodCards.astro`)**:
   - Build a structured per-adapter spec card grid rendered on scenario pages
     (A/V and Voice) and `Method & data`, populated directly from `run.json`:
     pinned component versions/SHAs, transport & topology, observed video/audio
     encoders & decoders, shipped bitrate demand & observed ladder/simulcast
     layers, requested vs applied `latency_budget`, signaling path (in-band vs
     off-link), Opus mode (`voip` vs `audio`), `cpu_limited_pct` badge when
     present on `seed`, and scenario-specific disclosures (such as `bw-drop`'s
     0 ms propagation delay).

3. **Add copyable "Reproduce this exact cell" receipt on cell pages**:
   - On both A/V (`site/src/pages/[suite]/[scenario]/[mode]/[adapter].astro`)
     and Voice (`site/src/pages/voice/[scenario]/[adapter].astro`) cell pages,
     render a compact `<details>` / card showing the exact measured git commit,
     copyable `nix develop --command python3 -m runner ...` / `runner.voice`
     command for that adapter/scenario/mode/seed, and the verified profile /
     corpus SHA-256s from `files.json` / `report.json`.

4. **Verify**:
   - Add tests in `site/test/pages.test.ts` and `site/test/lib.test.ts`
     covering comparator route generation, Methodology Card rendering across
     both A/V and Voice synthetic fixtures, and repro receipt formatting.
   - Run `just check` and `just ci`.

## Required

- [Add diagnostic runner flags, typed VoiceRow, and Voice black-box blindness](/quest/m0/harness-diagnostics-and-voice-blindness.md) - supplies the `--mode` and `--seed` flags used in cell repro receipts

## Related

- [Publish the first A/V run and launch bench.moq.dev](/quest/m1/site-and-schedule.md) - surfaces comparator and cards on live runs
- [Enforce WebRTC CPU-limitation gates and widen browser drain tail](/quest/m0/cpu-limitation-and-drain-hardening.md) - populates `cpu_limited_pct` displayed on Methodology Cards when present
- [Align server uplink ladder demand, CPU-only decode guard, and codec/CC metadata](/quest/m0/bias-server-uplink-and-decode-parity.md) - populates live `h264_profile`, `bitrate_mode`, `gop_s`, `audio_bitrate_bps`, `opus_mode`, and `congestion_control` fields shown on Methodology Cards
- [Add one-command repro CLI, preflight doctor, and quest-free just recipes](/quest/m1/one-command-repro-and-doctor.md) - supplies `--cache`, `just doctor`, and `just smoke` repro entry points
- [Generate static SVG charts, overlaid timelines, and summary reports in publish](/quest/m1/publish-static-reports.md) - provides static non-JS counterparts for `README.md` and `moq.dev`
