# [S] Fix Voice registry validation, static report layout, synthetic blobs, and doc drift

## Goal

Close verified defects landed in the Voice registry, static reports, and site
([moq-dev/bench#253](https://github.com/moq-dev/bench/pull/253),
[#257](https://github.com/moq-dev/bench/pull/257),
[#259](https://github.com/moq-dev/bench/pull/259),
[#262](https://github.com/moq-dev/bench/pull/262),
[#281](https://github.com/moq-dev/bench/pull/281)) without touching A/V runner
or adapter paths (safe to run concurrently ahead of A/V Epoch 1 launch): fix
`grader/voice/registry.py` validation and `--epoch` wiring, fix 7-column SVG
overflow and missing-`reply` crashes in `publish/report.py` / `llms.ts`,
replace 161 KB of opaque synthetic `.json.gz` fixtures with minimal readable
JSON, and fix verified site legend and README inaccuracies.

## Plan

Grounded in the 2026-12-29 24-hour PR audit (all changes are Voice/report/site
scoped and preserve published Epoch 1 & Voice Epoch 1/3 schemas):

- **Fix `grader/voice/registry.py` & `site/src/lib/voice/registry.ts` (#262)**:
  - Update `_kinds(number)` (`grader/voice/registry.py:137-140`) to resolve
    swept `-max-*` scenario names (e.g., `blackout-500-mid-max-150` ->
    `uplink-blackout`) instead of returning `None` and bypassing `applies()`.
  - Update `validate(report, schema)` (`grader/voice/registry.py:199-208`) to
    fail loud when an intermediate nested container (such as
    `downlink.latency_ms`) is neither `None` nor a `dict` (currently silently
    treated as missing optional keys).
  - Flush `sys.stderr` alongside `sys.stdout` before `os.execve` in `choose()`
    (`grader/voice/registry.py:125`).
  - Wire `registry.choose(parser)` (`--epoch`) into `publish/__main__.py`
    (sole owner of this wiring, consumed by `verify-voice-epoch-4.md`'s
    `bench.yml` rehearsal dispatch; refuse `publish upload` on a staged epoch
    while allowing `publish check` and `publish preview` for staged rehearsals).
  - Align staged Epoch 4 visibility between Python (`readable_epoch`) and
    TypeScript (`site/src/lib/voice/registry.ts:15`): explicitly document and
    enforce one rule (site & `publish report` may render staged rehearsal
    previews while `publish upload` and public site builds refuse staged
    unreleased epochs).
- **Fix `publish/report.py`, `site/src/lib/llms.ts`, and `Tradeoff.astro`
  (#253, #257, #281)**:
  - Widen/re-space the `CALLER` SVG table in `publish/report.py:137-146` so 7
    columns (including `"Speech arrived ms"` and range strings) do not overlap
    horizontally (`step = 838 / 7 = 119.7 px` currently clips bold headers and
    values).
  - Guard `data["groups"].get("reply")` in `publish/report.py:316` and
    `voice.groups.reply?.scenarios.at(-1)` in `site/src/lib/llms.ts:20` (sole
    owner of these missing-`reply` guards, referenced by
    `voice-epoch-4-reply-dropout-metrics.md`) so partial previews lacking
    `reply` do not crash with `KeyError` / `TypeError`.
  - Fix `site/src/components/voice/Tradeoff.astro:91` (`ms <= ends.late`
    matching line 162's rendered mark so a tick drawn at `ms === ends.late`
    always shows its legend).
  - Update `profiles/voice/schema.toml:8` to reflect `AGENTS.md` Rule 7's
    current wording (protocol identity color is neutral; heat shading remains
    strictly for `objective` delivery completeness).
- **Replace 161 KB of opaque synthetic `.json.gz` fixtures (#262)**:
  - Keep real published `publish/fixtures/voice-epoch-1.json.gz`.
  - Replace synthetic `publish/fixtures/voice-epoch-2.json.gz` (79 KB, Epoch 2
    was never published) and `publish/fixtures/voice-epoch-3.json.gz` (82 KB,
    synthetic) with compact, diffable JSON fixtures testing historical schema
    19/20 backward-compatibility in `publish/test_publish.py` and
    `site/test/data.test.ts` (note: keep a real or minimal schema-20 fixture
    covering published Voice Epoch 3 without carrying 161 KB of opaque binary
    synthetic blobs in git).
- **Fix verified documentation inaccuracies (#259, #266)**:
  - Fix `adapters/voice-moq-js/README.md:28` (currently claims the agent sets
    `max_latency_ms` as both min and max; `adapters/voice-moq-js/agent.ts:184`
    sets `{ max: budget }` only).
  - Add `adapters/compile.py` to the Shared modules table in
    `adapters/README.md`.
- **Validation**:
  - Add regression tests in `grader/test_voice.py`, `publish/test_publish.py`,
    and `site/test/` covering swept `-max-*` kind resolution, non-dict nested
    metrics rejection, missing-`reply` preview rendering, non-overlapping
    7-column SVG headers, `Tradeoff.astro` `ms === ends.late` legend, and
    compact schema-19/20 compatibility fixtures.
  - Run `just check` and `just ci`.

## Hosts

- linux - grader, publish, and site test suites run on Linux

## Related

- [Voice Epoch 4: add reply added-delay metric and start-of-reply dropouts](/quest/m3/voice-epoch-4-reply-dropout-metrics.md) - extends `publish/report.py` and `llms.ts` for Epoch 4 reply dropouts using the missing-`reply` guards added here
- [Verify and cut over to Voice Epoch 4](/quest/m3/verify-voice-epoch-4.md) - consumes the `publish/__main__.py` `--epoch` wiring added here
