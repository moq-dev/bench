# [S] Verify and cut over to Voice Epoch 4

## Goal

Rehearse the complete staged Voice Epoch 4 matrix (`#248`–`#252`, `#269`,
`#270`, harness-owned agent clocks, unified browser AEC room, incommensurate
pilot, per-seed blackout offsets, start + mid reply dropouts, and
`downlink.added_delay_ms`) end-to-end on Linux and `nixos`, verify backward
compatibility with retained Voice Epochs 1–3 on `bench.moq.dev`, and cut the
active Voice default over to Epoch 4 safely (deleting temporary Epoch 3 adapter
compatibility branches only after the post-merge rehearsal is green).

## Plan

Decided 2026-12-28 (maintainer, `/quest-plan`):

- ✅ Keep Voice Epoch 3 (PR `#257`, already merged and published in run
  `52414651836`) immutable and cut over all batched `#248`–`#252` fixes
  together as **Voice Epoch 4** in one verified cutover quest so we pay only
  one full `nixos` Voice rehearsal and publication sweep (rejected: cut over
  per issue across Epochs 4–8).

Decided 2026-12-29 (maintainer, `/quest-plan` 24-hour PR audit & `#269` import):

- ✅ Make Voice Epoch 4 the complete, long-lived Voice methodology reset before
  cutover (avoiding an immediate Voice Epoch 5): include `#269`
  (`downlink.added_delay_ms` and `tts-blackout-{500,1500}-{start,mid}` at the
  default setting since `max_latency_ms` covers only caller uplink, keeping
  `drops > 0` and `unsent_share >= 0.5` unmodified), fix `speech_arrived_ms`
  chunk-end straddle bias, re-gate all `kind == "clean"` cells (`clean-max-100`,
  `clean-max-5000`) under objective Clean integrity gates (`AGENTS.md` Rule 4),
  require 16 kbps Opus & telephone-band ViSQOL rejection proof before accepting
  any `min_visqol_mos` adjustment in `#279`, and confirm `(1500, -6)` AEC
  separation of uncancelled MoQ JS in `#277` (rejected: defer `#269` to Epoch 5;
  sweep reply dropouts on an unused uplink limit; weaken ViSQOL floor without
  degraded-codec proof).

Implementation steps:

- **Add pre-cutover `nixos` rehearsal support to `.github/workflows/bench.yml`**:
  - Add an optional `epoch` `workflow_dispatch` input honored **only** when
    `action == 'rehearse'`, forwarding `--epoch <N>` to **both**
    `python3 -m runner.voice` and `python3 -m publish check --suite voice`
    (consuming the `publish/__main__.py` `--epoch` flag),
    so staged Voice Epoch 4 can be measured and validated end-to-end on the
    `nixos` benchmark host **before** flipping `active = 4` on `main`.
- **Rehearse the full staged Voice Epoch 4 matrix (`--epoch 4`)** on Linux /
  `nixos` and verify:
  - Every Clean seed (`clean`, `clean-max-100`, `clean-max-5000`) passes
    objective capture integrity gates (`AGENTS.md` Rule 4) AND scores
    `buzz_ms == 0` on clean rows (`#251`), with verified 16 kbps Opus and
    telephone-band ViSQOL rejection.
  - `nat-rebind` (`recovery_timeout_ms = 8000` per `#312`) verifies kernel `veth-c` rotation (`10.231.0.1 -> 10.231.0.3`),
    gives Chrome ~3 s of headroom past its ~6.1 s disconnect + 0.3 s ICE restart
    without coin-flipping on the deadline, preserves stack-observed
    `rebind_detected_ms` (even when `rebinds == 0`, or `null` when undetected),
    and scores non-migrating stacks honestly without voiding the run (`#248`).
  - Uplink `blackout-*` (`start_ms` offsets `[0, 150, 350]` ms, swept across
    `[100, 1000, 5000]`), mid-reply `tts-blackout-{500,1500}-mid`
    (`after_ttfa_ms = 500`, offsets `[-150, 0, 100]` ms), and start-of-reply
    `tts-blackout-{500,1500}-start` (`after_ttfa_ms = 0`, offsets `[0, 0, 0]`
    ms) pass all anti-bypass checks including kernel `drops > 0` and
    `unsent_share >= 0.5` on every seed (`#249`, `#269`).
  - `downlink.added_delay_ms` (paired with `downlink.speech_coverage_pct`,
    `downlink.audio_coverage_pct`, and `downlink.underruns`) is reported
    neutrally on all non-`aec` rows, charted vs. `downlink.speech_coverage_pct`
    on `mid` reply dropouts while `downlink.ttfa_ms` stays charted (with
    `downlink.added_delay_ms` shown beside it) on `start` reply dropouts across
    static SVG reports, `just quick`, `llms.txt`, and the interactive site
    (`#269`).
  - `aec` runs all browser rows through `adapters/chromium/room.py` with full
    `capture_settings`, verifies `echoCancellation: false` on MoQ JS, and
    records the WER, entity, ERLE, and AECMOS spread between AEC3 and the
    uncancelled baseline (`#250`). Cutover requires the three-seed browser sweep
    to clearly separate every working canceller from the baseline by ERLE, with
    each canceller at least 10 dB above the uncancelled baseline in every seed.
    ERLE alone would pass the `#250` failure (24.1 dB with 94.1% WER at 0 dB
    ENR), so each canceller must also stay below 60% WER and beat the
    baseline's WER in every seed. Keep #250 open until both are measured.
  - Finish the remaining three-seed browser sweep before cutover. Compare the
    staged runtime settings, room acoustic onset, SFU hand-off, and voice
    timelines, then publish the paired browser measurements. The current
    evidence records the LiveKit single-factor controls and valid MoQ JS seeds
    1 through 3. WER failure is repeatable, but the entity ranking remains open
    until the browser sweep is incorporated in the cutover rehearsal.
  - Month abbreviations (`Aug` / `August`) normalize cleanly (`#252`),
    `speech_arrived_ms` shows zero intra-chunk discount on zero-backlog speech,
    exact 2 ms playout waits use nanosecond-rounded `audio.unbroken()` (`#302`),
    and `voice-moq-js` completes all seeds cleanly on dedicated `nixos`
    following PR `#280`'s teardown and concurrency fixes.
  - Rows that can skip late speech run every caller test at 100 ms, 1 s (the
    default) and 5 s, and caller (`mid`/`end`) and reply (`start`/`mid`)
    dropouts both last 0.5 and 1.5 s (32 profiles / 207 cells total; `#269`,
    `#270`).
- **Verify site & report backward compatibility**:
  - Build the site locally with retained published Voice Epochs 1 & 3 alongside
    the staged Voice Epoch 4 bundle and verify every page, chart (including
    Epoch 4 `tts-blackout-1500-start.svg` / `tts-blackout-1500-mid.svg` and
    retained Epochs 1–3 `tts-blackout-2000.svg`), audio player, `llms.txt`,
    and `publish report` output renders cleanly (including older Epoch 1 & 3
    `run.json` files without embedded table metadata or
    `downlink.added_delay_ms`).
- **Rename what the active epoch names, in the cutover commit**:
  `tts-blackout-500` / `tts-blackout-2000` become `tts-blackout-500-mid` /
  `tts-blackout-1500-mid` (with `tts-blackout-{500,1500}-start` covered in
  live, netem, publish, and site tests), `README.md`'s `tts-blackout-2000.svg`
  link becomes `tts-blackout-1500-mid.svg`, and `-max-150` / `-max-3000` become
  `-max-100` / `-max-5000`, in `runner/quick.py`, the Voice adapters'
  `test_live.py`, `runner/test_voice*.py`, `publish/test_publish.py`,
  `site/test/voice.test.ts` (30 → 32 profiles, 187 → 207 cells),
  `runner/fixtures/tc.json`, `README.md`, `runner/README.md`,
  `runner/voice/README.md`, `grader/README.md`, and `publish/README.md`.
- **Cut over active default safely with atomic rollback**:
  - Once the pre-cutover `--epoch 4` `nixos` rehearsal is green, flip
    `active = 4` in `profiles/voice/epochs.toml` (leaving
    `profiles/voice-epoch-{1,3}/` immutable per `AGENTS.md` Rule 6) and
    update `runner/README.md`, `grader/README.md`, and `publish/README.md`—
    keeping the `--epoch 3` adapter compatibility branches intact through this
    cutover commit so reverting the cutover commit restores Voice Epoch 3
    cleanly without breaking the monthly cron.
  - After merge (well clear of the monthly `0 8 2 * *` cron), dispatch
    `.github/workflows/bench.yml` (`rehearse` on `voice`) with default inputs;
    if it fails, immediately revert the whole cutover commit before the next
    cron. Once the post-merge default `rehearse` is green (if
    [Publish scheduled runs from a fast-forwarded release/bench ref](/quest/m3/decouple-cron-release-ref.md)
    has landed), confirm every cron-enabled suite (`av` if enabled, plus
    `voice`) has a green default `rehearse` on that exact `main` commit per the
    shared-ref promotion rule before fast-forwarding `release/bench` so the
    next scheduled Voice cron publishes Epoch 4 without releasing unrehearsed
    A/V code.
  - Only after the post-merge default `nixos` rehearsal is green, delete the
    now-obsolete Epoch 3 adapter compatibility branches (old MoQ JS Web Audio
    room, old `nat-rebind` watchers, old agent 1× pacing loops) in a follow-up
    cleanup PR.
- Run `just check` and `just ci`.

## Required

- [Voice Epoch 4: fix timing pilot collision and month abbreviations](/quest/m3/voice-epoch-4-pilot-and-normalizer.md) - pilot and normalizer fixes must land before Epoch 4 rehearsal
- [Voice Epoch 4: shipped-stack nat-rebind non-recovery with live netem coverage](/quest/m3/voice-epoch-4-nat-rebind.md) - fair `nat-rebind` handling (`#248`) and `recovery_timeout_ms = 8000` (`#312`) must land before rehearsal
- [Fix exact 2 ms wait rounding in grader/audio.py:unbroken() for new epochs](/quest/m3/fix-audio-unbroken-rounding.md) - Epoch 4 exact-2 ms rounding fix (`#302`) must land before rehearsal

## Hosts

- linux - full Voice Epoch 4 two-netns netem rehearsal runs on Linux

## Closes

- [moq-dev/bench#250](https://github.com/moq-dev/bench/issues/250) - unified AEC room & calibration

## Related

- [moq-dev/bench#248](https://github.com/moq-dev/bench/issues/248) - `nat-rebind` fairness
- [moq-dev/bench#249](https://github.com/moq-dev/bench/issues/249) - per-seed blackout phase offsets
- [moq-dev/bench#251](https://github.com/moq-dev/bench/issues/251) - pilot vs. `buzz_ms`
- [moq-dev/bench#252](https://github.com/moq-dev/bench/issues/252) - month abbreviations
- [moq-dev/bench#269](https://github.com/moq-dev/bench/issues/269) - reply dropout added-delay metric and start/mid placements
- [moq-dev/bench#302](https://github.com/moq-dev/bench/issues/302) - exact 2 ms wait rounding in `grader/audio.py:unbroken()`
- [moq-dev/bench#312](https://github.com/moq-dev/bench/issues/312) - raise Voice Epoch 4 `recovery_timeout_ms` to 8000 ms for Chrome headroom
