# [M] Voice Epoch 4: reply-dropout added-delay metric and start/mid/end latency sweep

## Goal

Close [moq-dev/bench#269](https://github.com/moq-dev/bench/issues/269) inside
staged Voice Epoch 4 before cutover: add a reply-dropout added-delay metric to
`profiles/voice/schema.toml`, expand Epoch 4 reply dropouts to test `1500 ms`
at `start`, `mid`, and `end` (plus `500 ms` at `mid`) across all
`swept_max_latency_ms` (`[100, 1000, 5000]`), enforce a kernel-verified
`already_buffered` anti-bypass rule for `placement = "end"` (`AGENTS.md` Rule
2), and update static charts and the Voice results site to show added reply
delay beside speech heard instead of misusing TTFA for mid/end dropouts.

## Plan

Decided 2026-12-29 (maintainer, `/quest-plan` 24-hour PR audit):

- ✅ Fold full Issue `#269` into staged Voice Epoch 4 before cutover (rather
  than deferring to Voice Epoch 5 or omitting the latency sweep):
  - **Metric**: add `downlink.added_delay_ms` (`since_schema = 21`) measuring the
    furthest the reply fell behind (`max` matched 10 ms downlink latency) minus
    how far behind it started (initial baseline latency over the opening
    matched speech), paired with `downlink.speech_coverage_pct` and
    `downlink.silence_pct` (`AGENTS.md` Rule 6). Keep `downlink.ttfa_ms` for
    start-sensitive tests (`start`, `clean`, etc.) while charting
    `downlink.added_delay_ms` vs `downlink.speech_coverage_pct` on mid/end
    reply dropouts so stalls like `ws-opus`'s 1,637 ms p99 delay are visible
    rather than hidden behind TTFA.
  - **Scenario matrix**: run `tts-blackout-1500-start`, `tts-blackout-1500-mid`,
    `tts-blackout-1500-end`, and `tts-blackout-500-mid` in staged
    `profiles/voice-epoch-4/policy.toml` (with per-seed offsets), and sweep all
    four across `swept_max_latency_ms = [100, 5000]` (plus default `1000` ms)
    on budgeted MoQ rows (only 4 rows are budgeted, adding ~16 min to a monthly
    run while directly testing `VISION.md`'s faster-than-real-time TTS thesis
    at tight 100 ms skip caps) (rejected: default 1000 ms only; defer to Epoch
    5; duplicate all 3 placements at 500 ms too).
  - **End-placement anti-bypass rule (`AGENTS.md` Rule 2)**: at `tts_speed = 6`,
    an 8.09 s reply finishes synthesis in 1.35 s, so an `end` blackout hits an
    idle link for pre-buffering MoQ/WebSocket stacks while hitting live
    streaming audio for real-time WebRTC. For `placement = "end"`, accept a
    capture iff kernel counters prove **either**:
    1. Live traffic hit the blackout (`unsent_share >= 0.5` and blackout
       `drops > 0`), **or**
    2. The reply legitimately crossed the impaired link *before* the blackout
       began (`pre_blackout_crossed_bytes >= 0.5 * encoded_bytes.down`,
       verified from `clsact`/`veth` counters, AND `tts_handoff_ms` proves
       6× synthesis finished before `blackout_start_ms`), recording
       `already_buffered: true` in `impairment.report.json` and `run.json` and
       rendering it explicitly beside the results (rejected: waive `unsent_share`
       without pre-blackout byte verification; fail pre-buffered rows).

Implementation steps:

- **Declare `downlink.added_delay_ms` in `profiles/voice/schema.toml`**
  (`since_schema = 21`, paired with `downlink.speech_coverage_pct` and
  `downlink.silence_pct`, `better = "lower"`, non-negative float, nullable when
  no speech arrived, included in downlink tables, report columns, and
  `just quick`) and compute it in `grader/voice/score.py:score_downlink()` (and
  `publish/synthetic_voice.py`).
- **Update staged `profiles/voice-epoch-4/policy.toml` & `runner/voice/matrix.py`**:
  - Define `[scenarios.tts-blackout-500-mid]` (`placement = "mid"`,
    `after_ttfa_ms = 500`), `[scenarios.tts-blackout-1500-start]`
    (`placement = "start"`, `after_ttfa_ms = 150` — starting immediately after
    `first_audio` with non-negative per-seed offsets so the blackout hits
    before substantial pre-buffering), `[scenarios.tts-blackout-1500-mid]`
    (`placement = "mid"`, `after_ttfa_ms = 500`), and
    `[scenarios.tts-blackout-1500-end]` (`placement = "end"`,
    `after_ttfa_ms = 4000`, inside the real-time 8.09 s reply while well after
    6× synthesis's 1.35 s completion).
  - Include `kind == "downlink-blackout"` scenarios in `swept_max_latency_ms`
    expansion when `epoch >= 4` (leaving Epochs 1–3 matrices immutable).
  - Ensure `tts-blackout-1500-start` seed offsets never schedule a negative
    `after_ttfa_ms` before `first_audio` (e.g., `start` uses `[0, 100, 200]` or
    clamps cleanly in policy).
- **Enforce kernel-verified `already_buffered` anti-bypass for `placement = "end"`**:
  - In `runner/voice/impairment.py`, keep strict `unsent_share >= 0.5` and
    `drops > 0` for `start` and `mid` placements.
  - For `placement = "end"`, accept either `(unsent_share >= 0.5 and drops > 0)`
    (`already_buffered = False`) or kernel-verified pre-blackout delivery
    (`pre_blackout_crossed_bytes >= 0.5 * encoded_bytes.down` and final
    `tts_handoff_ms` before blackout onset -> `already_buffered = True`),
    persisting `already_buffered` in `impairment.report.json` and `run.json`.
- **Update `publish/report.py`, `site/src/lib/llms.ts`, and Voice site views**:
  - In `publish/report.py:316` and `site/src/lib/llms.ts:20`, handle missing
    `groups.reply` safely, pick the explicit reply scenarios cleanly across
    swept budgets, and chart `downlink.added_delay_ms` vs
    `downlink.speech_coverage_pct` for `mid`/`end` reply dropouts (keeping
    `downlink.ttfa_ms` for `start` and Epochs 1–3 retained runs).
  - In `site/src/components/voice/Tradeoff.astro` and `site/src/lib/voice/run.ts`,
    render budgeted MoQ stacks' three max-latency lanes on reply dropouts (just
    like caller dropouts) and disclose `already_buffered` when a stack finished
    delivering before an `end` dropout.
- **Validation**:
  - Add unit tests in `grader/test_voice.py`, `runner/test_voice.py`,
    `publish/test_publish.py`, and `site/test/voice.test.ts` covering
    `downlink.added_delay_ms` (0 ms for pre-buffered reply, positive spike for
    mid-reply stall, `null` on complete loss), `placement = "end"`
    `already_buffered` acceptance vs rejection when `< 50%` crossed pre-blackout,
    swept Epoch 4 reply matrix generation, and retained Epoch 1–3 report/site
    compatibility.
  - Run live Voice netem tests on `--epoch 4` for `tts-blackout-1500-{start,mid,end}`
    and full `just check` / `just ci` on Linux.

## Required

- [Voice Epoch 4: deterministic per-seed blackout offsets](/quest/m3/voice-epoch-4-blackout-offsets.md) - establishes Epoch 4 per-seed blackout offsets and `publish/voice.py` epoch-gated reply copy

## Hosts

- linux - Voice grader, netem anti-bypass, publisher, and site tests run on Linux

## Closes

- [moq-dev/bench#269](https://github.com/moq-dev/bench/issues/269)

## Related

- [Verify and cut over to Voice Epoch 4](/quest/m3/verify-voice-epoch-4.md) - rehearses and cuts over staged Voice Epoch 4
