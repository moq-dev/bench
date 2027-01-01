# [M] Redesign Voice AI pages with audio waveforms, curated overview, and simpler bars

## Goal

Make the Voice AI benchmark pages (`/voice/`, `/voice/[scenario]/`, and
`/voice/[scenario]/[adapter]/`) far easier for a human to scan and verify by
ear and eye: embed interactive dual-channel SVG audio waveforms with shaded
blackout/rebind windows and live playheads beside every key clip, lead
`/voice/` sections with curated protocol leads plus a one-click toggle to show
all 10 stacks, simplify the 8-column dual-tone trade-off rows to clean delay
and loss numbers with objective completeness/interruption flags, replace the
raw ERLE echo table with an audible transcript/waveform comparison, and fold
full multi-table metric/methodology walls into `<details>` drawers.

Boundaries:

- Preserve all raw data rigor: keep `uplink.speech_arrived_ms`,
  `uplink.trailing_lost_ms`, `uplink.speech_coverage_pct`,
  `downlink.added_delay_ms`, `aec.erle_db`, seed spreads, and comparability
  notes in tooltips, detail drawers, cell pages, `run.json`, `summary.json`,
  `results.md`, and `llms.txt` (`AGENTS.md` Rule 6).
- Never introduce subjective color-graded delay/WER thresholds, an opaque
  composite score, or a "Winner" badge (`AGENTS.md` Rule 7).
- Remain compatible with both published Voice Epoch 3 and staged Voice Epoch 4
  (`rebinds`, `downlink.added_delay_ms`, `seed_links`) without breaking
  [Verify and cut over to Voice Epoch 4](/quest/m3/verify-voice-epoch-4.md).

## Plan

Decided 2026-12-31 (maintainer, `/quest-plan` from live `bench.moq.dev` audit):

- ✅ Embed static interactive SVG audio waveforms (source vs. received
  channels, blackout/rebind shading, click-to-seek live playhead) beside Voice
  players so humans can literally see gaps, late bursts, and leaked echo while
  listening (rejected: keeping 192 bare play buttons with no visual audio
  feedback).
- ✅ Lead `/voice/` sections with curated protocol leads and simplified
  single-number delay/loss rows, paired with a one-click `"Show all stacks"`
  toggle and progressive disclosure for `Arrives vs. Ends` / trailing loss /
  full tables (rejected: showing all 10 stacks × 3 budgets in an 8-column wall
  by default).
- ✅ Decided 2027-01-01 (maintainer, 24h audit): keep heat/warning shading
  strictly for objective completeness and interruption (speech coverage,
  trailing loss, outages) and keep delay and WER bars/numbers neutral with
  inline shortfall badges whenever turns are cut short or incomplete
  (`AGENTS.md` Rules 6–7).

Implementation steps:

- **Interactive audio waveform component
  (`site/src/components/voice/Waveform.astro`, `site/src/scripts/channels.ts`)**:
  - Render a compact, static inline SVG waveform looked up strictly by
    `(cellPath, seed)` via `voicePreview(run, cellPath, seed)` from
    `site/src/lib/previews.ts` (`120` peak bins, generated for every seed of
    the latest Voice run so seed-switched rows on scenario and cell pages
    always match their exact `<audio>` clip and `seed_links[seed]`):
    - Subtle muted background bars/outline for the source channel (caller or
      synthesized reply) and crisp protocol-colored foreground bars for what
      the listener actually received, so dropped words, stretched bursts, and
      echo leakage jump out visually.
    - Overlay shaded blackout or `New address` bands using the exact seed's
      link steps (`seed_links[seed] ?? links`).
    - Include a live playhead line driven by `channels.ts` while that row's
      audio plays, plus click-to-seek directly on the waveform (and graceful
      fallback to the bare `Play.astro` button if a seed has no preview).
  - Keep stereo channel routing (`Heard` / `Said` / `Both`) working cleanly in
    `channels.ts` on pages that expose `Channels.astro`.
- **Upgrade `/voice/` hero (`site/src/components/voice/Heard.astro`)**:
  - Keep the opening struck-out/substituted transcript diff for the flagship
    mid-sentence dropout.
  - Embed the interactive `Waveform.astro` right beside each row's Play button
    and transcript so humans see the 1.5 s dropout gap and hear the result in
    one glance.
  - Simplify the right-hand headline stats to **2 crisp numbers** (`Delay` and
    `Words missed`), moving `to arrive` vs. `to finish` and seed metadata into
    hover tooltips / caption text.
- **Curated leads & simplified trade-off lanes
  (`site/src/components/voice/Tradeoff.astro`,
  `site/src/components/voice/Home.astro`)**:
  - Add a clean CSS-only **`Protocol leads` / `All stacks`** toggle per section
    (defaulting to protocol leads: Chrome WebRTC, MoQ JS Direct with its
    budgets, and WebSocket Opus; expanding cleanly to all 10 stacks in place so
    every measured cell remains in the built HTML).
  - Simplify each lane from 8 cramped columns down to clean human essentials:
    - Stack name + budget pill, Play + compact `Waveform.astro`, **1 clear
      delay number + neutral bar** (`Turn delay` or `Reply delay`), and **1
      clear loss number + bar** (`Words wrong` neutral; `Reply lost`, i.e.
      `100 - downlink.speech_coverage_pct`, shaded as objective completeness),
      with objective completeness/interruption shading and an inline shortfall
      badge whenever a turn is cut short or speech coverage is degraded
      (`AGENTS.md` Rules 6–7).
    - Keep `uplink.speech_arrived_ms` (arrived vs. finished),
      `uplink.trailing_lost_ms`, `speech_coverage_pct`, seed min–max, and IQR
      in the hover/focus tooltip (`data-lines`), screen-reader text, and cell
      pages.
- **Human-first Echo section (`site/src/components/voice/Echo.astro`)**:
  - Replace the opaque `ERLE (dB)` table on `/voice/` with visual/audible rows
    for each browser stack showing:
    - Stack name + plain-English canceller badge (`Chromium AEC3` vs. `No
      canceller`),
    - Play button + interactive `Waveform.astro` (making leaked far-end echo
      immediately visible alongside near-end speech),
    - Struck-out double-talk transcript preview (`Words.astro`) + **Words
      missed** headline number,
    - Raw `ERLE`, `AECMOS`, `Speech coverage`, and seed spread in hover
      tooltips and one click away on `/voice/aec/`.
- **Streamlined Voice scenario (`/voice/[scenario]/index.astro`) and cell
  (`/voice/[scenario]/[adapter].astro`) pages**:
  - Lead `/voice/[scenario]/` with **Transcript diff + Interactive Waveform +
    Play** and 2–3 clean human numbers per stack (`Delay`, `Words missed` /
    `Reply lost`, `Speech heard`).
  - On `/voice/[scenario]/[adapter]/`, pair the `<audio>` player with the
    interactive `Waveform.astro` (and keep `Delay.astro` scrubber right below
    it) plus a compact 3-number hero summary.
  - Fold the multi-table `Numbers.astro`, `MethodCards.astro`, and raw
    `Evidence` JSON dumps behind `<details>` drawers (`"All metrics & seed
    spreads"`, `"Stack setup & methodology"`, `"Raw files & JSON"`).
- **Tests & documentation**:
  - Update `site/test/voice.test.ts` (and `site/test/scripts.test.ts` for
    waveform playhead/seek behavior) to verify:
    - Interactive SVG waveforms render on `/voice/` (`Heard`, `Tradeoff`,
      `Echo`), `/voice/[scenario]/`, and cell pages with accurate blackout/
      rebind bands, and every rendered waveform's seed mechanically matches its
      paired `Play` button's / `<audio>`'s exact seed across all Epoch 3 and
      Epoch 4 scenarios (including reply tests and seed-switched views).
    - Curated-leads default + `"Show all stacks"` toggle renders every measured
      Voice cell in HTML and preserves every play link for the middle seed.
    - Simplified headline lanes keep delay and `Words wrong` (WER) bars
      neutral, shade objective completeness/interruption (`Reply lost` /
      speech coverage, trailing loss, outages, flagging cut-short or
      low-coverage rows inline), and retain full paired context
      (`speech_arrived_ms`, `trailing_lost_ms`, `speech_coverage_pct`,
      `downlink.added_delay_ms`, `aec.erle_db`, seed spreads) in tooltips,
      folded tables, cell pages, and `llms.txt`.
    - Both Voice Epoch 3 and staged Voice Epoch 4 (`BENCH_VOICE_EPOCH=4`) build
      and pass tests cleanly.
  - Update the Voice design invariants in `site/README.md`.
  - Run `just check` and `just site`.

## Required

- [Generate media preview stills and audio waveforms for site builds](/quest/m5/generate-site-media-previews.md) - provides precomputed Voice stereo waveform peak envelopes in `previews/manifest.json`

## Related

- [Redesign A/V home page with visual hero, human scorecard, and objective completeness cues](/quest/m5/redesign-av-home-for-humans.md) - parallel human-first redesign for Video Calls
- [Verify and cut over to Voice Epoch 4](/quest/m3/verify-voice-epoch-4.md) - Voice Epoch 4 cutover whose `rebinds`, `seed_links`, and `downlink.added_delay_ms` fields remain supported
