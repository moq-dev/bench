# [M] Redesign Voice AI scenario and cell pages to match the new overview

## Goal

Carry the hand-drawn style of `/voice/` into the pages behind it
(`/voice/[scenario]/` and `/voice/[scenario]/[adapter]/`): see and hear what
each agent got, next to two or three numbers, with every table one fold away.

Boundaries:

- Keep every metric, seed spread, comparability note, and raw file on the page,
  in a tooltip or a `<details>` drawer (`AGENTS.md` Rule 6).
- Color only what was missing or cut short. Delay and wrong words stay neutral,
  and there is no composite score or winner (`AGENTS.md` Rule 7).
- Build Voice Epoch 3 and staged Voice Epoch 4 alike.

## Plan

Decided 2027-01-01 (maintainer, from three rounds of mockups): few words, no
taglines, no film stills, and drawings in the style of moq.dev. The overview
shipped first. It supplies `Row.astro` (one call as a line), `Faces.astro`, the
pen in `site/src/lib/pen.ts`, and the completeness scale in
`site/src/lib/severity.ts`.

- **Lines that play (backed by `traces.json` + unified playback controller):**
  draw each clip on the scenario and cell pages from precomputed `traces.json`
  (delivered by
  [Precompute verified visual traces in publish and remove public HTTP scraping from site builds](/quest/m5/precomputed-visual-traces.md),
  eliminating browser-side WAV decoding), with the exact seed's outage shaded.
  Unify `site/src/scripts/preview.ts` and `site/src/scripts/channels.ts` into
  one shared media-row playback controller so `/voice/` overview, scenario, and
  cell waveforms (as well as `/video/` lines) all share a paused-aware `.now`
  playhead, click-to-seek on the drawn line, and accessible controls.
- **Echo (`/voice/aec/`):** lead with each stack's canceller, line, and
  struck-out transcript. Move ERLE, AECMOS, and the seed spread into tooltips.
- **Scenario page:** lead with transcript, line, and two numbers (delay, and
  words wrong or reply lost), each with its shortfall. Keep `Tradeoff.astro`
  only if it still answers something that the lines do not.
- **Cell page:** the same three parts for one stack, above the delay scrubber.
- **Fold the rest:** `Numbers.astro`, `MethodCards.astro`, and the evidence
  links go into labeled `<details>` drawers.
- **Tests:** a drawn clip always matches its player's seed, a shortfall always
  shows beside its number, and every metric is still in the page.
- Update `site/README.md`, then run `just check` and `just site`.

## Required

- [Precompute verified visual traces in publish and remove public HTTP scraping from site builds](/quest/m5/precomputed-visual-traces.md) - supplies precomputed per-seed Voice waveforms in `traces.json` so scenario and cell pages never decode raw WAVs in the browser

## Related

- [Redesign A/V scenario, cell, and comparator pages to match the new overview](/quest/m5/redesign-av-scenario-and-compare.md) - the same change for Video
- [Verify and cut over to Voice Epoch 4](/quest/m3/verify-voice-epoch-4.md) - its `rebinds`, `seed_links`, and `downlink.added_delay_ms` fields must keep working
