# [L] Publish Voice AI shootout view (bench.moq.dev/voice), R2 bundles, and monthly schedule

## Goal

Extend the static Astro site at `bench.moq.dev` with a dedicated `/voice`
shootout view backed by an independent `voice-latest.json` index, immutable R2
artifact bundles (`runs/voice-epoch-<epoch>/<run-id>/...`), and an independent
monthly + `workflow_dispatch` `azure-x64` workflow (publishing `voice-epoch-1`
as soon as `0.22.x` contenders verify and automatically lighting up
`voice-epoch-2` barge-in and `voice-epoch-3` Wasm Sonora AEC3 panels when those
epochs publish), then file a `moq-dev/moq.dev` follow-up issue to link and
promote `bench.moq.dev/voice`.

## Plan

Decided 2026-12-18 (maintainer, `/quest-import` on
[moq-dev/bench#10](https://github.com/moq-dev/bench/issues/10) and
[moq-dev/bench#8](https://github.com/moq-dev/bench/issues/8)–[moq-dev/bench#9](https://github.com/moq-dev/bench/issues/9)):

- ✅ Epoch phasing: publish `voice-epoch-1` (`suite: "voice"`, `epoch: 1`) on
  `0.22.x` axes first without waiting on `0.23` barge-in or `0.24` Wasm AEC,
  using epoch-driven rendering so `voice-epoch-1` shows zero empty placeholder
  tabs and automatically lights up `voice-epoch-2` (`epoch: 2`) barge-in and
  `voice-epoch-3` (`epoch: 3`) Sonora AEC3 panels once published.
- ✅ Independent Voice AI index & workflow: publish `voice-latest.json` via an
  independent monthly/`workflow_dispatch` `azure-x64` workflow (all-or-nothing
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
- **Independent R2 publishing & monthly `azure-x64` workflow
  (`.github/workflows/bench-voice.yml` or independent job):**
  - Monthly cron + `workflow_dispatch` running on self-hosted `azure-x64`
    (never GitHub-hosted runners or pull requests; PR/branch workflows stay
    read-only with write secrets scoped to protected-branch environments).
  - Runs the active Voice AI epoch matrix under the exclusive host benchmark
    lock, uploads immutable `runs/voice-epoch-<epoch>/<run-id>/...` bundles to
    R2, and updates `voice-latest.json` ONLY when every required
    `(adapter, scenario, seed)` cell passed Clean gates and anti-bypass
    verification (all-or-nothing per suite, independent of `m1`'s `latest.json`
    so Voice AI never blocks conferencing updates).
- **Launch & promotion:**
  - Verify a full validated `voice-epoch-1` run renders cleanly on
    `bench.moq.dev/voice` with working Pareto charts and playable side-by-side
    conversation clips.
  - File a follow-up issue in `moq-dev/moq.dev` to link `bench.moq.dev/voice`
    from the Voice AI blog posts and ask the maintainer to try and promote it.

## Required

- [Public interactive index site (bench.moq.dev), R2 artifacts, and monthly azure-x64 schedule](/quest/m1/site-and-schedule.md) - shared Astro site shell, R2 deployment pipeline, and `azure-x64` runner setup
- [Verify all Voice AI graders end-to-end against pinned corpus](/quest/m2/voice-grader/README.md) - verified `voice-epoch-1` report schema, transcripts, and playable clips
- [Verify all 0.22.x voice-epoch-1 contenders end-to-end](/quest/m2/voice-harness/epoch-1-verify.md) - verified `0.22.x` `voice-epoch-1` bundle (launches without waiting on `0.23` barge-in or `0.24` Wasm AEC)

## Closes

- [moq-dev/bench#10](https://github.com/moq-dev/bench/issues/10)
