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

- **Lines that play:** draw each clip on the scenario and cell pages as the
  overview does, with the exact seed's outage shaded, a playhead while it plays,
  and click to seek. Decode the clip in the browser when it is first needed, so
  the build does not fetch every recording. Keep the plain play button until
  then, and when decoding fails.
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

## Related

- [Redesign A/V scenario, cell, and comparator pages to match the new overview](/quest/m6/redesign-av-scenario-and-compare.md) - the same change for Video
- [Verify and cut over to Voice Epoch 4](/quest/m3/verify-voice-epoch-4.md) - its `rebinds`, `seed_links`, and `downlink.added_delay_ms` fields must keep working
