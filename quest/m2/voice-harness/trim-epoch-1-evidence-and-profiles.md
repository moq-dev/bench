# [S] Drop unused Voice comparison.mp4 and collapse 29 Voice profile TOMLs into policy.toml

## Goal

Before the first `voice-epoch-1` publication locks the schema, stop rendering
unused `comparison.mp4` waveform videos for Voice cells (eliminating 747 FFmpeg
encodes per full run) and collapse all 29 duplicate Voice scenario TOMLs into
`profiles/voice-epoch-1/policy.toml` as the single source of truth.

## Plan

Decided 2026-12-24 (maintainer, `/quest-plan`):

- ✅ Drop Voice `comparison.mp4` rendering before the `2027-01-05` launch
  (rejected: keep encoding unused Voice MP4s). `AGENTS.md` Rule 6 requires
  playable MP4 **or** `conversation.wav`; `bench.moq.dev/voice` embeds only
  `conversation.wav` and `reply.wav`.
- ✅ Delete all 29 scenario TOMLs under `profiles/voice-epoch-1/` (9 of which
  are byte-identical `pareto-*` copies) and generate each cell's immutable
  seeded `profile.toml` from `profiles/voice-epoch-1/policy.toml` (rejected:
  delete only the 9 `pareto-*` copies; keep all 29 files).
- ✅ Keep what is genuinely useful rather than cutting LoC for its own sake:
  retain the already-tested `barge-in` scorer in `grader/voice/score.py` and
  `grader/test_voice.py` (needed directly by
  [barge-in-023](/quest/m2/voice-harness/barge-in-023.md) in the next epoch),
  retain `runner/calibrate.py` (reproduces epoch-1 Clean VMAF/ViSQOL floors),
  and retain active CLI wrappers (`grader/grade`, `grader/stamp`,
  `grader/voice/grade`, `grader/voice-calibrate`).

Implementation steps:

- Remove `_render_evidence`, `_srt_time`, and `comparison.mp4` generation from
  `grader/voice/score.py`; drop `"comparison.mp4"` from `EVIDENCE` in
  `grader/voice/report.py`, `grader/voice/calibrate.py`,
  `publish/synthetic_voice.py`, `publish/test_publish.py`, and
  `site/src/voice/lib/files.ts`.
- Bump Voice `SCHEMA_VERSION` in `grader/voice/report.py`,
  `profiles/voice-epoch-1/policy.toml`, and `site/src/lib/data.ts` (`KNOWN`) in
  one clean pre-publication bump.
- Encode each scenario's link parameters (delay, rate/burst/queue/batch, steps)
  directly in `profiles/voice-epoch-1/policy.toml`, delete the 29 per-scenario
  TOML files, synthesize each cell's seeded `profile.toml` in
  `runner/voice/matrix.py` via `tomli_w` (matching `runner/matrix.py`), and
  remove the obsolete 55-LoC cross-file drift checks in `validate_profiles()`.
- Share Levenshtein alignment between `grader/voice/score.py` and
  `publish/voice.py` (`errors()`), and remove the unused `grader/voice-stamp`
  wrapper (update `grader/README.md` to use `grader/stamp --voice`).
- Run `just check` and `just ci`.

## Hosts

- linux - Voice runner and netem checks run on Linux

## Related

- [moq-dev/bench#9](https://github.com/moq-dev/bench/issues/9) - parent Voice AI harness issue
- [moq-dev/bench#10](https://github.com/moq-dev/bench/issues/10) - parent Voice site issue
- [Add 0.23 barge-in rows, post-interrupt wire bytes, and bump to voice-epoch-2](/quest/m2/voice-harness/barge-in-023.md) - reuses the retained barge-in scorer
