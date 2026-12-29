# [M] Voice Epoch 4: reply-dropout added-delay metric and start/mid/end placements

## Goal

Close [moq-dev/bench#269](https://github.com/moq-dev/bench/issues/269) inside
staged Voice Epoch 4 before cutover: add a reply-dropout added-delay metric to
`profiles/voice/schema.toml`, expand Epoch 4 reply dropouts to test `1500 ms`
at `start`, `mid`, and `end` (plus `500 ms` at `mid`) at the default setting,
enforce a kernel-verified `already_buffered` anti-bypass rule for
`placement = "end"` (`AGENTS.md` Rule 2), and update static charts, labels,
and the Voice results site to show added reply delay beside speech heard
instead of misusing TTFA for mid/end dropouts.

## Plan

Decided 2026-12-29 (maintainer, `/quest-plan` 24-hour PR audit & review):

- ✅ Fold Issue `#269` into staged Voice Epoch 4 before cutover (rather than
  deferring to Voice Epoch 5):
  - **Metric**: add `downlink.added_delay_ms` (`since_schema = 21`) measuring the
    furthest the reply fell behind (`max` matched 10 ms downlink latency) minus
    how far behind it started (initial baseline latency over the opening
    matched speech), paired with `downlink.speech_coverage_pct` and
    `downlink.silence_pct` (`AGENTS.md` Rule 6). Keep `downlink.ttfa_ms` for
    start-sensitive tests (`start`, `clean`, etc.) while charting
    `downlink.added_delay_ms` vs `downlink.speech_coverage_pct` on mid/end
    reply dropouts so stalls like `ws-opus`'s 1,637 ms p99 delay are visible
    rather than hidden behind TTFA.
  - **Scenario matrix (no reply max-latency sweep)**: run
    `tts-blackout-1500-start`, `tts-blackout-1500-mid`, `tts-blackout-1500-end`,
    and `tts-blackout-500-mid` in staged `profiles/voice-epoch-4/policy.toml`
    (with per-seed offsets) at the default setting only—do **not** sweep
    `downlink-blackout` across `swept_max_latency_ms`. `max_latency_ms` only
    configures the agent's uplink consumer (`adapters/voice-moq-native/src/agent.rs:101`,
    `adapters/voice-moq-js/agent.ts:185`), while callers play replies with a
    fixed lookahead and no skip cap (`caller.rs:17,281-285`: 30 s;
    `page.js:115-121` and `run:34`: 10 s; `runner/voice/matrix.py:140`: *"A
    limit covers only what the caller says"*). Sweeping replies would add ~96
    identical captures measuring noise under misleading labels; testing
    caller-side reply skip caps requires a real receiver-side cap first
    (rejected: sweep `downlink-blackout` across `[100, 1000, 5000]`; defer
    `#269` to Epoch 5; duplicate all 3 placements at 500 ms too).
  - **End-placement anti-bypass rule (`AGENTS.md` Rule 2)**: at `tts_speed = 6`,
    an 8.09 s reply finishes synthesis in 1.35 s, so an `end` blackout
    (`after_ttfa_ms = 5500`, ~68% into the 8.09 s reply, leaving ~1 s after
    recovery) hits an idle link for pre-buffering MoQ/WebSocket stacks while
    hitting ~18.5% (`1.5 s / 8.09 s`) of live streaming audio for real-time
    WebRTC. For `placement = "end"`, evaluate the **live-traffic branch first**
    and accept a capture iff kernel counters in `runner/voice/impairment.py`
    prove:
    1. **Live traffic hit the blackout**: `drops > 0`, `restored[0] > lost[0]`,
       and `share >= 0.15` (calibrated for a 1.5 s end blackout spanning 18.5%
       of the 8.09 s reply, whereas `start` and `mid` keep `share >= 0.5`) ->
       `already_buffered = False`, **or**
    2. **The reply had already finished crossing the impaired link before the
       blackout began**: `share < 0.05` (at most 5% of encoded bytes sent
       during/after the blackout, i.e., `>= 95%` crossed before `loss_start`,
       tolerating occasional QUIC/WebSocket keepalive pings dropped during the
       blackout rather than requiring `drops == 0`), overall directional byte
       floor (`2 * wire >= encoded_bytes` and `2 * impaired >= encoded_bytes`)
       passes, AND `tts_handoff_ms` proves 6× synthesis completed before
       `blackout_start_ms` -> `already_buffered = True`, persisted in
       `impairment.report.json` and `run.json` and disclosed explicitly beside
       the results. Anything in the middle (`0.05 <= share < 0.15`, or
       `share >= 0.15` with `drops == 0`) fails loud, and a half-delivered reply
       cannot claim `already_buffered` (rejected: require `drops == 0`, which
       voids MoQ on its 3 s QUIC keepalive ping; keep `share >= 0.5` on `end`,
       which a real-time 8.09 s WebRTC reply cannot reach; check
       `already_buffered` before live traffic; waive `unsent_share` without
       pre-blackout verification).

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
    `after_ttfa_ms = 5500`, ~68% into the real-time 8.09 s reply — mirroring
    `blackout-1500-end` at ~70% of the caller utterance and leaving ~1 s after
    recovery — while well after 6× synthesis's 1.35 s completion).
  - Keep `downlink-blackout` un-swept in `runner/voice/matrix.py` (only caller
    `direction == "up"` non-AEC tests sweep `swept_max_latency_ms`).
  - Ensure `tts-blackout-1500-start` seed offsets never schedule a negative
    `after_ttfa_ms` before `first_audio` (e.g., `start` uses `[0, 100, 200]` or
    clamps cleanly in policy).
- **Enforce kernel-verified `already_buffered` anti-bypass for `placement = "end"`**:
  - In `runner/voice/impairment.py`, keep strict `unsent_share >= 0.5` and
    `drops > 0` for `start` and `mid` placements.
  - For `placement = "end"`, check the live-traffic branch first
    (`drops > 0 and restored[0] > lost[0] and share >= 0.15` ->
    `already_buffered = False`), and only otherwise accept
    `already_buffered = True` if `share < 0.05` (at least 95% of encoded bytes
    crossed before `loss_start`, tolerating dropped QUIC/WebSocket keepalive
    pings without requiring `drops == 0`), the directional byte floor passes,
    and final `tts_handoff_ms < blackout_start_ms`, persisting
    `already_buffered` in `impairment.report.json` and `run.json`.
- **Update labels, group copy, `publish/report.py`, `site/src/lib/llms.ts`,
  and Voice site views**:
  - Update `publish/voice.py:181-183` so Epoch 4 reply dropouts include their
    `placement` in both `label` and `about` (e.g., `"1.5 s dropout at the start
    of the reply"`, `"1.5 s dropout in the middle of the reply"`, `"1.5 s
    dropout at the end of the reply"`) while leaving Epoch 1–3 labels intact.
  - Update the reply group intro text (`publish/voice.json:4`, or epoch-gated
    group copy in `publish/voice.py`) so Epoch 4 does not claim every reply
    dropout starts `"half a second into the agent's reply"`.
  - In `publish/report.py` and `site/src/lib/llms.ts` (relying on
    [Fix Voice registry validation, static report layout, synthetic blobs, and doc drift](/quest/m3/harden-voice-registry-and-reports.md)
    for the missing-`reply` guards), pick explicit reply charts cleanly and
    chart `downlink.added_delay_ms` vs `downlink.speech_coverage_pct` for
    `mid`/`end` reply dropouts (keeping `downlink.ttfa_ms` for `start` and
    retained Epoch 1–3 runs).
  - In `site/src/components/voice/Tradeoff.astro` and `site/src/lib/voice/run.ts`,
    plot `downlink.added_delay_ms` beside `downlink.speech_coverage_pct` on
    `mid`/`end` reply dropouts and disclose `already_buffered` when a stack
    finished delivering before an `end` dropout.
- **Validation**:
  - Add unit tests in `grader/test_voice.py`, `runner/test_voice.py`,
    `publish/test_publish.py`, and `site/test/voice.test.ts` covering
    `downlink.added_delay_ms` (0 ms for pre-buffered reply, positive spike for
    mid-reply stall, `null` on complete loss), `placement = "end"` live-traffic
    precedence and `already_buffered` acceptance (including with a dropped
    keepalive ping) vs rejection on partial delivery (e.g., `share == 0.10` or
    un-dropped `share >= 0.15`), distinct start/mid/end labels
    and group copy, and retained Epoch 1–3 report/site compatibility.
  - Run live Voice netem tests on `--epoch 4` for `tts-blackout-1500-{start,mid,end}`
    and full `just check` / `just ci` on Linux.

## Required

- [Voice Epoch 4: deterministic per-seed blackout offsets](/quest/m3/voice-epoch-4-blackout-offsets.md) - establishes Epoch 4 per-seed blackout offsets and `publish/voice.py` epoch-gated reply copy

## Hosts

- linux - Voice grader, netem anti-bypass, publisher, and site tests run on Linux

## Closes

- [moq-dev/bench#269](https://github.com/moq-dev/bench/issues/269)

## Related

- [Fix Voice registry validation, static report layout, synthetic blobs, and doc drift](/quest/m3/harden-voice-registry-and-reports.md) - owns the missing-`reply` guards in `publish/report.py` and `site/src/lib/llms.ts`
- [Verify and cut over to Voice Epoch 4](/quest/m3/verify-voice-epoch-4.md) - rehearses and cuts over staged Voice Epoch 4
