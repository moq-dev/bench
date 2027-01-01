# [M] Add multi-content deterministic A/V corpus (60 fps gaming and sharp-text screen share)

## Goal

Expand `grader/stamp.py`, `grader/video.py`, `runner/calibrate.py`, and staged
A/V Epoch 3 (`profiles/epoch-3/`) beyond the single looped 10 s 720p24→30fps
talking-head clip (`VISION.md` North-Star Bet #4) with two additional
deterministic, open-license content fixtures: (1) a native **60 fps high-motion
gaming** clip (testing rapid motion, bitrate adaptation, and true 60 fps frame
cadence), and (2) a **sharp-text screen-share** clip (paired with the
already-defined `screen-share` 1000 ms latency preset, testing crisp UI/code
legibility without blurry downscaling), while keeping uniform black-box
optical barcodes, native resolution verification, and Clean gates intact
(`AGENTS.md` Rules 4 & 6).

## Plan

Decided 2027-01-01 (maintainer, `/quest-plan` vision backlog audit; refined
after round-1 review):

- ✅ Add 2 orthogonal content classes (high-motion 60 fps gaming + sharp-text
  screen share) alongside the talking-head clip rather than multiplying every
  network scenario by every clip; pair each new content class strictly with
  the scenarios that isolate its failure mode (e.g., gaming on `clean`,
  `av-bloat-game-stream`, and trace/cellular; screen-share on `clean` and
  `low-bw` / `screen-share` preset) to avoid unprincipled matrix bloat
  (`VISION.md` Anti-Goals).

Implementation steps:

- **Pin open-license multi-content fixtures (`grader/stamp.py`,
  `profiles/epoch-3/`)**:
  - Select and SHA-256 pin two deterministic lossless/reference sources:
    - High-motion native 720p60 gaming/action source (CC/open-license, zero
      repeated-frame cadence padding so 60 fps cadence jitter and freeze
      thresholds `max(3T, T + 150 ms)` with `T = 1000/60 ms` reflect real
      motion).
    - Sharp-text 720p30 (or 1080p30 if calibrated cleanly within CPU limits)
      code/terminal/UI scrolling screen-share source (deterministically
      rendered or pinned lossless clip with high-frequency text edges).
  - Parameterize `grader/stamp.py`, `grader/video.py`, and `grader/grade.py`
    by source FPS (`fps = 30 | 60`), canvas dimensions, and content fixture ID
    (keeping Epoch 1 on `sintel` and Epoch 2 on `tears-of-steel`, both 720p30,
    for strict Rule 6 immutability). Add the fixtures to `CLIPS` in
    `grader/stamp.py`, which each epoch's policy picks from by name.
- **Extend `runner/calibrate.py` & verify real-time CPU headroom**:
  - Extend `runner/calibrate.py` (which currently encodes only the epoch's 720p clip with
    offline `libx264` and `libopus`) to accept fixture selection and test
    180p–720p downscaled rungs across both `libx264` and `kodecs-h264`,
    confirming barcode CRC readability at 180p–720p and non-corrupt Clean VMAF
    floors on both new clips.
  - Retain WebRTC's existing `cpu_limited_pct` checks (`runner/transport.py`:
    `0%` on Clean, `<= 2%` on impaired) and separately verify real-time native
    60 fps encoding headroom on the GPU-less Linux host (confirming clean
    `host.py` idle/wait and real-time sender pacing without inventing an
    unbacked native `cpu_limited_pct` field).
- **Wire staged Epoch 3 runner, publisher, and site content grouping**:
  - Allow `[scenarios.<name>]` in `profiles/epoch-3/scenarios.toml` to declare
    `content = "talking-head" | "gaming-60fps" | "screen-share"`, propagate
    fixture metadata through `runner/stamped.py`, `grader/report.py`,
    `publish/run.py`, and `site/`, and keep `profiles/epoch-1/` and
    `profiles/epoch-2/` byte-identical.
- **Tests**:
  - Add stamper, 60 fps freeze/cadence oracle, calibrator, and multi-content
    `grade()` tests in `grader/test_golden.py` and `grader/test_oracles.py`,
    plus Epoch 3 matrix/cache tests in `runner/test_runner.py` and
    `test_epochs.py`.
- Run `just check` and `just ci`.

## Required

- [Add deterministic real-world packet-trace replay engine in runner/netns.py](/quest/m10/deterministic-packet-trace-replay.md) - creates the staged `profiles/epoch-3/` scaffold (`staged = 3`)

## Hosts

- linux - software H.264 60 fps calibration and live netem verification run on Linux

## Related

- [Add WHEP playback arm in staged A/V Epoch 3](/quest/m10/whep-playback-arm.md) - sibling staged A/V Epoch 3 contender
