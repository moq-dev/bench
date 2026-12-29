# [M] Voice Epoch 4: add reply added-delay metric and start-of-reply dropouts

## Goal

Add a downlink mid-reply added-delay metric (`downlink.added_delay_ms`) paired
with reply coverage, chart added delay vs. reply heard on mid-reply dropouts
(keeping `downlink.ttfa_ms` for start-of-reply dropouts), and add
start-of-reply dropout scenarios to staged Voice Epoch 4 without introducing
no-op downlink `max_latency_ms` sweeps or weakening kernel anti-bypass checks.

## Plan

Decided 2026-12-29 (maintainer, `/quest-import`):

- ✅ **Drop downlink `swept_max_latency_ms` sweeps** — keep `max_latency_ms`
  caller-only here: neither `adapters/voice-moq-native/src/caller.rs:281-289`
  nor `adapters/voice-moq-js/page.js:114-120` passes `max_latency_ms` to the
  caller's downlink player (upstream `@moq/watch` has no auto max-cap and Rust
  `moq-watch` adds `lookahead` on top of `max`), so sweeping `[100, 5000]` on
  replies would run 16–48 identical no-op MoQ cells (rejected: filing an
  upstream `moq-dev/moq` issue now; blocking `#269` on upstream downlink
  max-delay support).
- ✅ **Add `start` + `mid` placements at 500 ms and 1500 ms** — 4 downlink
  blackout scenarios total (+20 cells / +11% matrix, 187 → 207 cells, matching
  uplink's 2×2 blackout cardinality) and keep `#59`'s kernel `drops > 0` and
  `unsent_share >= 0.5` anti-bypass checks unmodified (rejected:
  `end`-of-playback ~6 s idle link requiring an `unsent_share` exemption +
  `already_delivered` flag; `end`-of-burst ~1.0 s into the 1.35 s wire burst
  with a lowered `min_unsent_share`).
- ✅ **Add `downlink.added_delay_ms = max(speech_latency) - first_matched_speech_latency`**
  (`since_schema = 21`, paired via
  `with = ["downlink.speech_coverage_pct", "downlink.audio_coverage_pct", "downlink.underruns"]`,
  `0` when unbroken, `null` when no speech arrives or on `aec`), charting
  `downlink.added_delay_ms` vs. `downlink.speech_coverage_pct` on `mid` reply
  dropouts and `downlink.ttfa_ms` vs. `downlink.speech_coverage_pct` (with
  `downlink.added_delay_ms` displayed beside it so any first-chunk scheduling
  race cannot hide a post-TTFA stall) on `start` reply dropouts across static
  reports, `just quick`, `llms.ts`, and the interactive site while preserving
  retained Epochs 1–3 compatibility (rejected: 200 ms median baseline; reusing
  existing `downlink.latency_ms.p99`).
- ✅ **Stage into Voice Epoch 4 (`schema_version = 21`)** as a `## Required`
  prerequisite to [Verify and cut over to Voice Epoch 4](/quest/m3/verify-voice-epoch-4.md)
  so we pay only one full `nixos` Voice rehearsal and publication sweep
  (rejected: deferring to Voice Epoch 5 (`schema_version = 22`); dropping `#269`).

Settled internal design choices:

- ✅ **Symmetric `tts-blackout-{500,1500}-{start,mid}` scenario names**: rename
  staged `tts-blackout-500` / `tts-blackout-1500` in
  `profiles/voice-epoch-4/policy.toml` to `tts-blackout-500-mid` /
  `tts-blackout-1500-mid` (`placement = "mid"`, `after_ttfa_ms = 500`) alongside
  `tts-blackout-500-start` / `tts-blackout-1500-start` (`placement = "start"`,
  `after_ttfa_ms = 0`) while keeping `profiles/voice-epoch-{1,2,3}/policy.toml`
  immutable. Matches uplink's `<kind>-<duration>-<placement>` convention
  (`blackout-{500,1500}-{mid,end}`), makes every URL, SVG filename, and
  `results.md` row self-documenting, and folds into the existing Epoch 4 cutover
  rename pass in `/quest/m3/verify-voice-epoch-4.md` (rejected: keeping
  asymmetric unplaced `tts-blackout-{500,1500}` beside `*-start`).
- ✅ **Multi-chart and per-place `since_schema` in `grader/voice/registry.py`**:
  let `column.chart` accept a string or list of chart IDs so
  `downlink.added_delay_ms`, `downlink.speech_coverage_pct`,
  `downlink.audio_coverage_pct`, and `downlink.underruns` can participate in
  both `"answer"` (start-of-reply: `ttfa_ms` vs. `speech_coverage_pct`, with
  `added_delay_ms` shown beside `ttfa_ms` in the table) and `"reply-mid"`
  (mid-reply: `added_delay_ms` vs. `speech_coverage_pct`) while
  `_check_pairs()` still enforces complete `with` coverage per chart, and let
  `column` / `quick` declare an optional `since_schema` so `downlink.underruns`
  and `downlink.audio_coverage_pct` satisfy `_check_pairs()` at schema 21
  without changing retained Epochs 1–3 `results.md` headers or active Epoch 3
  `just quick` output.
- ✅ **Gate `added_delay_ms` emission on `SCHEMA_VERSION >= 21`**: emit
  `downlink.added_delay_ms` in `grader/voice/score.py` only when
  `SCHEMA_VERSION >= 21` so active Voice Epoch 3 (`schema_version = 20`) stays
  unchanged and never fails `publish/voice.py:scores()`'s unlabelled-key check
  before cutover.

Implementation steps:

- **Stage start + mid reply dropouts and per-seed offset guards (`profiles/voice-epoch-4/policy.toml`, `runner/voice/matrix.py`)**:
  - Replace `[scenarios.tts-blackout-500]` and `[scenarios.tts-blackout-1500]`
    in `profiles/voice-epoch-4/policy.toml` with four `downlink-blackout`
    scenarios (`anchor = "first-audio"`, `direction = "down"`, same 20 ms /
    1 Mbps / 500 ms queue link):
    - `tts-blackout-500-start` (`blackout_ms = 500`, `after_ttfa_ms = 0`,
      `placement = "start"`, `tts_blackout_after_ttfa_offsets_ms = [0, 0, 0]`)
    - `tts-blackout-500-mid` (`blackout_ms = 500`, `after_ttfa_ms = 500`,
      `placement = "mid"`, inherits policy-level `[-150, 0, 100]`)
    - `tts-blackout-1500-start` (`blackout_ms = 1500`, `after_ttfa_ms = 0`,
      `placement = "start"`, `tts_blackout_after_ttfa_offsets_ms = [0, 0, 0]`)
    - `tts-blackout-1500-mid` (`blackout_ms = 1500`, `after_ttfa_ms = 500`,
      `placement = "mid"`, inherits policy-level `[-150, 0, 100]`)
  - Keep `_scenarios()` caller-only for `swept_max_latency_ms`, and keep
    `runner/voice/impairment.py` (`drops > 0`, `unsent_share >= 0.5`) and
    `runner/voice/network.py` anti-bypass checks unmodified.
  - In `runner/voice/matrix.py`:
    - Keep `_steps(policy, seed)` reading per-scenario
      `tts_blackout_after_ttfa_offsets_ms` / `uplink_blackout_start_offsets_ms`
      before falling back to `POLICY`, and raise `ValueError` if any computed
      blackout `start < 0` or `blackout_ms <= 0`.
    - Update `validate_profiles()` to call `_steps(policy, seed)` for every
      `seed in VOICE_SEEDS` (not only `_steps(policy)` with `seed=None`) so
      negative per-seed step times (such as `after_ttfa_ms = 0` inheriting
      `[-150, 0, 100]`) or incomplete offset arrays fail loud on import/load,
      and keep duplicate-scenario detection across seeds.
- **Score, validate, and calibrate `downlink.added_delay_ms` (`grader/voice/score.py`, `grader/voice/report.py`, `grader/voice/registry.py`, `profiles/voice/schema.toml`, `grader/voice/calibrate.py`)**:
  - In `grader/voice/score.py`:
    - In `score_downlink()` when `SCHEMA_VERSION >= 21`, compute
      `result["added_delay_ms"] = float(max(latency[tick] for tick in received) - latency[received[0]]) if received else None`
      from the same matched active-speech ticks
      `received = [tick for tick, value in enumerate(latency) if value is not None and active[tick * audio.STEP : (tick + 1) * audio.STEP].any()]`
      used by `downlink.ttfa_ms`. Because `latency[received[0]]` is included in
      the `max`, unbroken replies score `0.0`, complete outages score `None`,
      and constant `clock_origin_ms` offsets cancel out.
    - In `empty_downlink_scores()`, include `"added_delay_ms": None` when
      `SCHEMA_VERSION >= 21`.
    - In `grade()` on `scenario == "aec"`, also set `downlink["added_delay_ms"] = None`
      alongside `latency_ms=None, ttfa_ms=None` when `SCHEMA_VERSION >= 21`.
  - In `profiles/voice/schema.toml` and `grader/voice/registry.py`:
    - Add `[metrics."downlink.added_delay_ms"]` in `table = "agent"` with
      `label = "Reply delay added"`, `short = "added"`, `about` describing peak
      matched-speech playout lag minus initial matched-speech lag (`0` when
      unbroken, unavailable when no speech arrives or on `aec`), `unit = "ms"`,
      `better = "lower"`, `not = ["aec"]`,
      `with = ["downlink.speech_coverage_pct", "downlink.audio_coverage_pct", "downlink.underruns"]`,
      `type = "number"`, `min = 0`, `nullable = true`, `required = true`,
      `since_schema = 21`,
      `column = { label = "Reply added ms", order = 10, chart = ["answer", "reply-mid"] }`,
      and `quick = { label = "added delay (ms)", order = 8 }`.
    - Keep `downlink.ttfa_ms` paired with `with = ["downlink.speech_coverage_pct"]`
      and `chart = "answer"` (`order = 8`). Order `downlink.speech_coverage_pct`
      at `order = 9` (`chart = ["answer", "reply-mid"]`) so `"answer"` keeps
      `(downlink.ttfa_ms, downlink.speech_coverage_pct)` as its first two
      columns (X/Y axes) with `downlink.added_delay_ms` right beside them in
      the table (`order = 10`, schema 21+ only); keep `downlink.silence_pct` at
      `order = 11` (`chart = "answer"`), set `downlink.audio_coverage_pct` to
      `order = 12` (`chart = ["answer", "reply-mid"]`) plus
      `quick = { label = "reply audio", order = 9, since_schema = 21 }`, add
      `downlink.underruns` at `order = 13`
      (`column = { label = "Reply gaps", order = 13, chart = ["answer", "reply-mid"], since_schema = 21 }`,
      `quick = { label = "reply gaps", order = 10, since_schema = 21 }`), and
      keep `downlink.visqol_mos` as the highest-ordered column (`order = 14`) so
      retained Epochs 1–3 headers and
      `test_a_metric_added_to_the_registry_reaches_every_consumer` remain valid.
    - Update `grader/voice/registry.py` (`_check_pairs`, `columns`, `quick`) to
      support string-or-list `column.chart` and optional per-place `since_schema`
      (verifying every pair is present in the same `column`/`quick`/`chart` at
      every schema `>=` the metric's effective `since_schema`, and stripping
      `since_schema` from emitted `columns()` dicts).
    - In `grader/voice/report.py:validate()`, for `version >= 21` when
      `isinstance(report.get("downlink"), dict)` and `report.get("scenario") != "aec"`
      and `"ttfa_ms"` is present, require `(down["added_delay_ms"] is None) == (down["ttfa_ms"] is None)`.
  - In `grader/voice/calibrate.py`:
    - Keep the existing `"TTS stall"` capture (which zeros `[0, 1000)` and
      `[3000, 4500)` in place and checks `downlink.ttfa_ms` moving up) and add
      a mid-reply stall-delay control capture when `registry.SELECTED.number >= 4`
      that inserts a 1500 ms silent stall at 3000 ms (shifting post-stall speech
      rather than zeroing in place), asserting `downlink.added_delay_ms` (plus
      `silence_pct` and `underruns`) moves `"up"` while clean captures score
      `downlink.added_delay_ms == 0`.
  - Keep reporting strictly neutral (`AGENTS.md` Rules 4 & 7): never gate Clean
    or void/fail runs on `downlink.added_delay_ms` or start-of-reply
    expectations; publish misses honestly.
- **Update publisher, static SVG reports, synthetic fixtures, and `just quick` (`publish/voice.py`, `publish/voice.json`, `publish/synthetic_voice.py`, `publish/report.py`, `runner/quick.py`)**:
  - `publish/voice.py`:
    - Share placement wording (`{"early": "at the start", "start": "at the start", "mid": "in the middle", "end": "at the end"}`) and include placement in
      `downlink-blackout` `label` and `about` whenever `"placement"` is present
      (guaranteeing unique scenario labels while preserving legacy Epoch 1–3
      labels when `"placement"` is absent).
    - Read per-scenario `tts_blackout_after_ttfa_offsets_ms` (and
      `uplink_blackout_start_offsets_ms`) ahead of `VOICE_POLICY` so `run.json`
      records `seed_after_ttfa_offsets_ms = [0, 0, 0]` on `start` scenarios.
    - Add `"after_ttfa_ms"` to the sort tuple in `groups()`
      (`("blackout_ms", "rtt_ms", "start_ms", "after_ttfa_ms", "budget_ms")`)
      so Epoch 4 orders `tts-blackout-500-start`, `tts-blackout-500-mid`,
      `tts-blackout-1500-start`, `tts-blackout-1500-mid`.
  - `publish/voice.json`:
    - Replace the hardcoded `"starting half a second into the agent's reply"` in
      `groups.reply.about` with placement-accurate wording covering both
      start-of-reply and mid-reply dropouts.
  - `publish/synthetic_voice.py`:
    - In `gap()`, replace `policy.get("start_ms", 500)` with
      `policy["start_ms"] if policy["direction"] == "up" else policy["after_ttfa_ms"]`.
    - In `report()`, populate synthetic `downlink.added_delay_ms` when
      `SCHEMA_VERSION >= 21` and `kind != "aec"` (`0.0` on `clean`, non-zero
      spread on both `start` and `mid` blackouts — never assuming `start` has
      near-zero added delay, since `runner/netns.py`'s 10 ms poll and reverse-first
      `apply_step` can let early 6× reply chunks escape before `loss 100%` takes
      effect), and verify `backend()` / `bundle()` satisfy
      `verify_impairment(..., require_live_reply=True)` at `at = "0s"` as well
      as mid offsets.
  - `publish/report.py`:
    - Update `labels(data, chart)` to match both string and list `column["chart"]`.
    - In `charts()`, emit the longest `blackout_ms` reply chart per placement
      present in `data["groups"]["reply"]["scenarios"]`:
      - On `placement == "mid"` when `"downlink.added_delay_ms"` is in
        `data["metrics"]`: emit `<scenario>.svg` plotting
        `downlink.added_delay_ms` (X) vs. `downlink.speech_coverage_pct` (Y)
        with the remaining `labels(data, "reply-mid")` columns (`Reply audio %`,
        `Reply gaps`) in the table (ordering `(downlink.added_delay_ms, downlink.speech_coverage_pct)`
        first before passing to `scatter()`, e.g.
        `Reply speech and added delay · 1.5 s mid-reply dropout`).
      - On `placement == "start"`: emit `<scenario>.svg` plotting
        `labels(data, "answer")` — `downlink.ttfa_ms` (X) vs.
        `downlink.speech_coverage_pct` (Y) with `downlink.added_delay_ms`
        (`Reply added ms`), `Silence %`, `Reply audio %`, and `Reply gaps`
        right beside them in the table (e.g.
        `Reply speech and TTFA · 1.5 s start-of-reply dropout`), so any seed
        where initial chunks beat the qdisc change still exposes its post-TTFA
        stall.
      - When `placement` is absent (retained Epochs 1–3): keep emitting
        `tts-blackout-2000.svg` (`Reply speech and TTFA · 2 s dropout` via
        `labels(data, "answer")`).
  - `runner/quick.py`:
    - `VOICE_METRICS = registry.quick(registry.SELECTED.schema_version)`
      automatically surfaces `added delay (ms)`, `reply audio`, and `reply gaps`
      on Epoch 4 (`schema_version = 21`) without altering active Epoch 3.
    - Select `"tts-blackout-1500-mid"` in `VOICE_PROFILES` when
      `registry.SELECTED.number >= 4` (retaining `"tts-blackout-2000"` while
      `active = 3`, to be simplified at cutover).
- **Update interactive site and `llms.txt` (`site/src/lib/voice/run.ts`, `site/src/lib/readout.ts`, `site/src/lib/voice/files.ts`, `site/src/lib/llms.ts`, `site/src/components/voice/Tradeoff.astro`, `site/src/components/voice/Heard.astro`, `site/src/pages/voice/[scenario]/index.astro`)**:
  - `site/src/lib/voice/run.ts` & `site/src/components/voice/Heard.astro`:
    - Widen `VoiceScenario["placement"]` to `"early" | "start" | "mid" | "end"`
      and map `"start"` in `dropout()` and `Heard.astro`'s placement lookup.
    - Add a per-scenario `price(run, scenario)` helper selecting
      `downlink.ttfa_ms` on `placement === "start"` (with `downlink.added_delay_ms`
      included beside it in `also` and as the secondary visible delay readout
      whenever `run.metrics["downlink.added_delay_ms"]` exists),
      `downlink.added_delay_ms` on `mid` when
      `run.metrics["downlink.added_delay_ms"]` exists (Epoch 4+), and falling
      back to `downlink.latency_ms.p95` on retained Epochs 1–3; keep
      `downlink.speech_coverage_pct` as `lost` and
      `["downlink.audio_coverage_pct", "downlink.underruns"]` in `also`.
    - Update `shown(run, group)` to take the union of `price(run, scenario)`
      keys across all scenarios in the group.
  - `site/src/lib/readout.ts`:
    - Add `added_delay` to `NEVER` so null `downlink.added_delay_ms` renders as
      `"never"` / `"never arrived"` instead of `"none"`.
  - `site/src/components/voice/Tradeoff.astro`:
    - Resolve each panel's delay metric and axis heading from
      `price(run, run.scenarios[panel.name])` (`"Reply starts"` on `start`,
      `"Reply delay added"` on Epoch 4+ `mid`, `"Reply behind, p95"` on
      retained Epochs 1–3) with a shared ms scale across panels.
    - On `start` panels when `run.metrics["downlink.added_delay_ms"]` exists,
      render `downlink.added_delay_ms` visibly beside `downlink.ttfa_ms` in the
      left value column (mirroring the two-value `.both` column layout with an
      `Added` / `Starts` header, keeping the added-delay readout visible on
      narrow viewports rather than inheriting `.arrived`'s mobile `display: none`)
      as well as in the tooltip and accessible text, keeping the bar length
      strictly on `downlink.ttfa_ms` (no composite score per `AGENTS.md` Rule
      7) while ensuring a seed whose first chunks beat the qdisc change cannot
      hide a post-TTFA stall behind a low TTFA.
  - `site/src/pages/voice/[scenario]/index.astro`:
    - Order downlink `PRICE` with `downlink.ttfa_ms` first on `start` and
      `downlink.added_delay_ms` first on Epoch 4+ `mid` (including
      `downlink.speech_coverage_pct`, `downlink.audio_coverage_pct`, and
      `downlink.underruns`), preserving the Epoch 1–3 list when
      `downlink.added_delay_ms` is absent.
  - `site/src/lib/voice/files.ts` & `site/src/lib/llms.ts`:
    - Document `downlink.added_delay_ms` and its pairing/epoch availability in
      `VOICE_DOCS.rules`, and confirm `llms.ts` (`voice.groups.reply.scenarios.at(-1)`)
      points to `tts-blackout-1500-mid.svg` on Epoch 4 (and `tts-blackout-2000.svg`
      on retained Epochs 1–3).
- **Validation**:
  - `grader/test_voice.py`: unit tests for `downlink.added_delay_ms` (0 on
    unbroken reply, positive on mid-reply latency jump with clock-origin
    invariance, `None` when no speech arrives or on `aec`, omitted on schema 20,
    nullability check in `report.validate()`, multi-chart and per-place
    `since_schema` checks in `registry._check_pairs()`, and Epoch 4 2×2
    blackout length + placement symmetry).
  - `grader/voice-calibrate --verify --epoch 4`: verify the mid-reply
    stall-delay control moves `downlink.added_delay_ms` up while clean scores `0`.
  - `runner/test_voice.py`, `runner/test_voice_netem.py`, and
    `runner/test_runner.py`: verify Epoch 4's 32 profiles / 207 cells, `[0, 0, 0]`
    start offsets vs. `[-150, 0, 100]` mid offsets, negative start-time
    rejection in `validate_profiles()`, live Linux netem verification of a
    `start` downlink blackout (`drops > 0`, `unsent_share >= 0.5`,
    `scheduled_ms == anchor_ms`), and `quick` metrics on schema 21.
  - `publish/test_publish.py`: verify `test_retained_voice_epochs`,
    `test_a_metric_added_to_the_registry_reaches_every_consumer`, and Epoch 4
    synthetic bundle/report generation emitting both `tts-blackout-1500-start.svg`
    (TTFA vs. Reply heard, with `Reply added ms` in its table) and
    `tts-blackout-1500-mid.svg` (Added delay vs. Reply heard) with unique
    labels and accurate `seed_after_ttfa_offsets_ms`.
  - `site/test/voice.test.ts` & `site/test/data.test.ts`: verify Epoch 4 site
    rendering (`downlink.added_delay_ms` on `mid`, `downlink.ttfa_ms` with
    visible `downlink.added_delay_ms` readout beside it on `start`, `"never"`
    on null `added_delay_ms`, `llms.txt` SVG link) alongside retained Voice
    Epochs 1–3.
  - Run `just check` and `just ci`.

## Required

- [Voice Epoch 4: deterministic per-seed blackout offsets](/quest/m3/voice-epoch-4-blackout-offsets.md) - restores Epoch 4 per-seed blackout offset handling in `runner/voice/matrix.py` and `publish/voice.py` after `#278` is reverted

## Hosts

- linux - live Voice netem start-of-reply blackout tests and grader calibration run on Linux

## Closes

- [moq-dev/bench#269](https://github.com/moq-dev/bench/issues/269)

## Related

- [Fix Voice registry validation, static report layout, synthetic blobs, and doc drift](/quest/m3/harden-voice-registry-and-reports.md) - owns the missing-`reply` guards in `publish/report.py` and `site/src/lib/llms.ts`
- [Verify and cut over to Voice Epoch 4](/quest/m3/verify-voice-epoch-4.md) - rehearses and cuts over all staged Voice Epoch 4 changes together
