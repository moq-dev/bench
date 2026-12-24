# [M] Build the bench.moq.dev/voice view and Voice run workflow

## Goal

Extend the static site with a dedicated `/voice` shootout view backed by an
independent `voice-latest.json` index, immutable R2 bundles
(`runs/voice-epoch-<epoch>/<run-id>/...`) and an independent monthly +
`workflow_dispatch` workflow. Build it against real bundles from
local runs, so that launching is one validated run. No benchmark number goes
public here.

## Plan

Decided 2026-12-24 (afk, `/quest-afk`, after the maintainer answered "you can
launch whenever" to splitting this work): build the view before the contenders
finish verifying and [launch it](/quest/m2/voice-site-and-schedule.md) as its
own quest (alternative: wait for the verified bundle).

Decided 2026-12-18 (maintainer, `/quest-import` on
[moq-dev/bench#10](https://github.com/moq-dev/bench/issues/10) and
[moq-dev/bench#8](https://github.com/moq-dev/bench/issues/8)–[moq-dev/bench#9](https://github.com/moq-dev/bench/issues/9)):

- ✅ Epoch phasing: publish `voice-epoch-1` (`suite: "voice"`, `epoch: 1`) on
  `0.22.x` axes first without waiting on `0.23` barge-in or `0.24` Wasm AEC,
  using epoch-driven rendering so `voice-epoch-1` shows zero empty placeholder
  tabs and automatically lights up `voice-epoch-2` (`epoch: 2`) barge-in and
  `voice-epoch-3` (`epoch: 3`) Sonora AEC3 panels once published.
- ✅ Independent Voice AI index & workflow: publish `voice-latest.json` via an
  independent monthly/`workflow_dispatch` workflow (all-or-nothing
  per suite so Voice AI runs never block `m1` A/V conferencing updates;
  rejected: coupling Voice AI publication into `m1`'s `latest.json` gate).
- ✅ Raw paired metrics (`wer`, `entity_accuracy_pct`, `intelligible_turn_pct`,
  `end_of_turn_ms`, paired with `speech_coverage_pct`) and orchestrator-boundary
  `post_interrupt_wire_bytes` rather than an opaque composite latency formula.

Implementation steps:

- **Static `/voice` shootout view (`site/`):**
  - Add a dedicated `/voice` route cleanly separated from `m1`'s Bufferbloat
    and LiveTok-parity A/V conferencing suites, reading `voice-latest.json` and
    immutable `runs/voice-epoch-<epoch>/<run-id>/...` bundles from R2.
  - Display raw median + IQR across the 3 deterministic seeds paired with
    coverage:
    - Uplink prompt integrity: `wer`, `entity_accuracy_pct`,
      `intelligible_turn_pct`, and `end_of_turn_ms` paired with
      `speech_coverage_pct`, plus interactive **`max_latency` latency-vs-WER /
      entity-accuracy Pareto charts** across the bounded sweep.
    - Downlink faster-than-real-time TTS bursts: `ttfa_ms`, `underruns`,
      `silence_pct`, and ViSQOL v3 MOS paired with `audio_coverage_pct`.
    - Cold connect setup time across `20 ms` / `80 ms` / `200 ms` RTT and
      mid-utterance IP-rebind `rebind_words_lost` / `rebind_wer`.
    - Synthetic-RIR double-talk AEC: ERLE (dB), false barge-in rate, and
      double-talk WER (transparently showing where `libwebrtc` AEC3 wins or
      ties on `voice-epoch-1` baseline, and before/after Wasm Sonora AEC3
      automatically once `voice-epoch-3` publishes).
    - Barge-in panel (`barge_in_stop_ms`, `barge_in_post_stop_leak_ms`, and
      orchestrator `post_interrupt_wire_bytes`): rendered automatically when
      the active epoch contains barge-in scenarios (`voice-epoch-2`+), with
      zero empty placeholder tabs on `voice-epoch-1`.
  - Per-cell drill-down showing exact commit SHAs/versions, `adapter.json`
    (including Chrome WebRTC Tuned RED/FEC/DRED/NACK flags and `ws-opus` vs
    `ws-pcm16` wire format), unified `impairment.report.json`, synced reference
    vs Parakeet hypothesis transcripts with entity highlights,
    `voice-timeline.jsonl` charts, and embedded **playable side-by-side
    conversation clips** (`conversation.wav` / `comparison.mp4`).
  - Historical trend view strictly partitioned by `epoch` / `schema_version`
    (never mixing `voice-epoch-1`, `voice-epoch-2`, and `voice-epoch-3`).
- **Independent R2 publishing & monthly workflow
  (`.github/workflows/bench-voice.yml` or independent job):**
  - Monthly cron + `workflow_dispatch`, never pull requests. Measure on the
    runner that `bench.yml` measures on, and publish from GitHub-hosted runners
    (PR/branch workflows stay read-only with write secrets scoped to
    protected-branch environments).
  - Runs the active Voice AI epoch matrix under the exclusive host benchmark
    lock, uploads immutable `runs/voice-epoch-<epoch>/<run-id>/...` bundles to
    R2, and updates `voice-latest.json` ONLY when every required
    `(adapter, scenario, seed)` cell passed Clean gates and anti-bypass
    verification (all-or-nothing per suite, independent of `m1`'s `latest.json`
    so Voice AI never blocks conferencing updates).
  - Keep measuring apart from the write tokens the way `bench.yml` does: a
    sealed run, a fresh machine for each later job, and only the secrets each
    job needs ([publish/README.md](/publish/README.md), The workflow).
  - Leave the cron off until launch.

## Related

- [moq-dev/bench#10](https://github.com/moq-dev/bench/issues/10) - parent Voice site issue
