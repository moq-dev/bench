# [M] Uniform warmup prefix, steady-state grading window, and startup metrics

## Goal

Separate cold-start ramp from steady-state media quality across every `m0`
transport by introducing a uniform, declared post-warmup steady-state grading
window and first-class startup metrics (`time_to_first_frame_ms`,
`time_to_720p_ms`, `time_to_first_audio_ms`) in `grader/`, `runner/`, and
`profiles/epoch-1/`, while keeping all Clean quality, coverage, freeze, and
lip-sync gates strict and unchanged and closing the fixed-canvas Y4M blind spot
with per-frame native decoded dimensions in `timestamps.json`.

## Plan

Empirical diagnostics across all open `m0` browser adapter PRs proved that
grading a 10-second clip from `t = 0` conflates stock congestion-control / SFU
cold-start convergence with steady-state transport quality:

- [moq-dev/bench#22](https://github.com/moq-dev/bench/pull/22) (`webrtc-chrome-p2p`):
  stock Chromium 156.0.8078.4 libwebrtc GCC starts around 300–500 kbps, drops
  4 initial frames, and ramps `180p` (`0.157 s`) -> `270p` (`6.079 s`) -> `360p`
  (`10.111 s`) -> `540p` (`14.158 s`) -> **`720p` (`24.253 s`)** with zero
  network loss.
- [moq-dev/bench#20](https://github.com/moq-dev/bench/pull/20) (`webrtc-livekit-sfu`):
  stock 3-rung simulcast switches the subscriber to 720p layer 2 at `+1.45–1.58 s`
  (missing frames 0–44 while delivering 100% of frames 45–299, and taking up to
  10 s if LiveKit's packet tracker reactivates layer 2 after a startup stall).
- [moq-dev/bench#24](https://github.com/moq-dev/bench/pull/24) (`webrtc-mediasoup-sfu`):
  consumer starts on 360p spatial 1 and reaches 720p spatial 2 after missing
  frames 0–12 while delivering 100% of frames 13–299.

Decided 2026-12-20 (afk, `/quest-afk`, held for `/quest-back`):

- ✅ Update `profiles/epoch-1/` in place (`epoch = 1`) before first public
  publication and bump `SCHEMA_VERSION` in `grader/report.py` from `2` to `3`
  (retaining `SUPPORTED_SCHEMA_VERSIONS = (1, 2, 3)`, following the maintainer
  precedent on [moq-dev/bench#35](https://github.com/moq-dev/bench/pull/35);
  rejected: minting `profiles/epoch-2/` before `epoch-1` has ever shipped or
  published).
- ✅ Set a uniform `warmup_s = 30` seconds in `profiles/epoch-1/policy.toml`
  for every `m0` scenario (3× the 10 s Sintel loop, giving ~5.7 s headroom past
  stock Chrome P2P's 24.25 s ramp to 720p), and normalize `av-bloat.toml` /
  `av-staircase.toml` step times to a uniform `+10s` scored pre-drop baseline
  relative to steady-state start (`duration_s` 35 s / 65 s) instead of stacking
  an extra 30 s pre-roll (rejected: shorter `15 s` warmup that still fails stock
  Chrome P2P Clean; per-adapter warmup hacks; stacking 60 s pre-drop on
  `av-bloat`/`av-staircase`).
- ✅ Replace bare `video_ms: [...]` in `timestamps.json` with structured
  `video: [{"capture_ms": <float>, "width": <int>, "height": <int>}, ...]`
  (mirroring `audio: [...]`), cross-checked against `adapter.json["decoded_sizes"]`,
  so `grader/` measures exact `time_to_720p_ms` and enforces native `1280x720`
  on 100% of steady-state Clean frames (rejected: keeping Y4M canvas header as
  the only 720p check, which cannot detect upscaled lower layers or measure
  `time_to_720p_ms`; parallel `video_sizes` array that can desync).

Implementation steps:

- **Update `AGENTS.md`, `runner/README.md`, and `profiles/epoch-1/`:**
  - Update `AGENTS.md` Anti-Tamper Rules 4 and 6 to document the uniform
    declared warmup prefix, first-class startup metrics, steady-state Clean
    gating (including native 720p verification), and the pre-publication
    `epoch = 1` / `SCHEMA_VERSION = 3` bump (keeping strict epoch-bump locking
    for any change after first public publication).
  - Update `runner/README.md` (`Profiles and publication` and Clean gates) to
    document the pre-publication `epoch-1` update, how `av-bloat.toml` and
    `av-staircase.toml` split the original `moq-dev/moq` 30 s pre-roll into
    the uniform `warmup_s = 30` prefix plus a `+10s` scored pre-drop baseline,
    and that post-publication changes require a new epoch.
  - Add `warmup_s = 30` to `profiles/epoch-1/policy.toml` (keeping all `[clean]`
    quality, coverage, silence, and lip-sync thresholds unchanged) and normalize
    `av-bloat.toml` / `av-staircase.toml` (`duration_s = 35` / `65` with steps
    starting at `+10s` into the scored window: `10s, 25s` and `10s, 22s, 34s,
    46s`) so every dynamic profile has a uniform 10 s scored pre-drop baseline
    after warmup.
  - Keep `warmup_s` strictly inside `runner/` and `grader/` (never passed to
    adapters) so adapters play the full stamped input as an opaque black box
    and cannot change behavior at the scoring boundary.
- **Upgrade `timestamps.json` and `grader/` (`grader/grade.py`, `video.py`,
  `audio.py`, `report.py`, `evidence.py`, `README.md`):**
  - Parse `timestamps.json["video"]` as `[{"capture_ms", "width", "height"}]`
    requiring strictly increasing finite `capture_ms >= origin_ms` and positive
    integer dimensions per captured frame (`len(video) == len(cap)`).
  - Add `--warmup <seconds>` (default `0` for standalone CLI compatibility,
    always `POLICY["warmup_s"]` when invoked by `runner/`) to `grader/grade` and
    `grader.grade.grade()`, rejecting `warmup_s < 0` or `warmup_s >= duration_s`.
  - Compute first-class `startup` metrics across the full run from `origin_ms`:
    - `warmup_s`: declared warmup duration in seconds (`int`).
    - `time_to_first_frame_ms`: `capture_ms - origin_ms` of the first valid
      decoded barcode frame (`null` if none).
    - `time_to_720p_ms`: `capture_ms - origin_ms` of the first valid advancing
      barcode frame with native `width == 1280` and `height == 720` (`null` if
      never reached).
    - `time_to_first_audio_ms`: presentation time relative to `origin_ms` of the
      earliest matched 10 ms source audio window (`null` if no audio matched).
  - Restrict steady-state `video`, `audio`, and `av_sync` scoring strictly to
    reference frames `[warmup_frames, total_frames)` (`warmup_frames = warmup_s
    * 30`) and reference audio samples `[warmup_samples, total_samples)`
    (`warmup_samples = warmup_s * 48000`):
    - Preserve cross-boundary freeze continuity: seed steady-state `last_change`
      from the last fresh warmup frame (or expected steady-state origin if none)
      so a stall starting in warmup and persisting into the steady-state window
      counts as frozen steady-state time.
    - Build steady-state `video.resolution_histogram` from per-frame native
      `width x height` on scored frames (not the single Y4M canvas header).
    - Compute steady-state `audio_coverage_pct`, `visqol_mos`, `silence_pct`,
      `underruns`, `latency_ms`, and `av_sync` strictly over the steady-state
      reference interval without letting warmup silence or post-roll distort
      steady-state scores.
    - Keep `video.ttff_ms` removed or aligned cleanly with
      `startup.time_to_first_frame_ms` (prefer one canonical home under
      `startup`, no duplicate fields in the bumped schema).
  - Tag every `timeline.jsonl` record with `"phase": "warmup" | "steady"` (by
    `frame_id >= warmup_frames` for decoded frames, or capture time past the
    first steady-state frame / `warmup_s * 1000` for undecodable frames) and
    record each frame's native `width` and `height`. Annotate `comparison.mp4`
    with a live `WARMUP` / `SCORED` phase indicator in the timing overlay.
  - Bump `SCHEMA_VERSION` from `2` to `3` in `grader/report.py` (retaining
    `SUPPORTED_SCHEMA_VERSIONS = (1, 2, 3)` and keeping `EPOCH = 1`
    pre-publication) and require the `startup` section on schema v3 in
    `serialize()`.
- **Update `runner/` (`runner/__main__.py`, `runner/bundle.py`, `runner/matrix.py`,
  `runner/README.md`):**
  - Stamp `POLICY["warmup_s"] + POLICY["duration_s"][cell.scenario]` seconds per
    cell and invoke `grade(source, work, destination, warmup_s=POLICY["warmup_s"])`.
  - Cross-check full-run per-frame native dimensions in `timestamps.json`
    against `adapter.json["decoded_sizes"]` (sum and per-resolution counts must
    match exactly for Chromium/adaptive adapters).
  - Enforce the unchanged Clean baseline floors on the steady-state window PLUS:
    - 100% of steady-state Clean frames decoded at native `1280x720`,
    - `startup.time_to_first_frame_ms != null`,
    - `startup.time_to_first_audio_ms != null`, and
    - `startup.time_to_720p_ms != null` and `<= POLICY["warmup_s"] * 1000`.
  - Include `startup.time_to_first_frame_ms`, `startup.time_to_720p_ms`, and
    `startup.time_to_first_audio_ms` in `runner/bundle.py` `METRICS` and
    `index.json` 3-seed summaries.
- **Keep landed adapters green on `main`:**
  - Update `adapters/chromium/` (`media.mjs`, `worker.mjs`, `y4m.py`, `README.md`,
    `audio.test.mjs`, `test_y4m.py`), `adapters/webrtc-pion-p2p/`, and
    `adapters/webrtc-str0m-p2p/` to emit `timestamps.json["video"]` with
    per-frame native `{capture_ms, width, height}` so all existing `just ci`
    suites stay green.
- **Unit & negative tests (`grader/test_golden.py`, `runner/test_runner.py`):**
  - Prove a stream that ramps `180p -> 360p -> 720p` during warmup and runs
    clean 720p30 during steady-state passes Clean with accurate
    `time_to_first_frame_ms`, `time_to_720p_ms`, and `time_to_first_audio_ms`.
  - Negative tests: reject an upscaled `640x360` stream packed onto a `1280x720`
    Y4M canvas in steady-state Clean; reject a stall starting during warmup that
    persists into steady-state; reject `time_to_720p_ms > warmup_s * 1000` on
    Clean; reject mismatched `timestamps.json` native sizes vs `decoded_sizes`;
    verify steady-state audio silence/underruns ignore warmup silence while
    catching steady-state dropouts.

## Related

- [moq-dev/bench#19](https://github.com/moq-dev/bench/pull/19) - MoQ JS Relay adapter
- [moq-dev/bench#20](https://github.com/moq-dev/bench/pull/20) - LiveKit SFU adapter blocked on cold-start Clean
- [moq-dev/bench#22](https://github.com/moq-dev/bench/pull/22) - Chrome P2P adapter blocked on 24.25 s stock GCC ramp
- [moq-dev/bench#24](https://github.com/moq-dev/bench/pull/24) - mediasoup SFU adapter blocked on cold-start Clean
- [moq-dev/bench#35](https://github.com/moq-dev/bench/pull/35) - merged sample-scale audio alignment fix establishing `SCHEMA_VERSION = 2` with `EPOCH = 1` pre-publication
